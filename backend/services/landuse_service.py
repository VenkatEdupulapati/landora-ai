"""Baseline land-use standardization (10m UTM grid), statistics, and overlays."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import rasterio
from pyproj import Transformer
from rasterio.features import rasterize
from rasterio.transform import from_bounds
from rasterio.warp import Resampling, reproject
from shapely.geometry import shape
from shapely.ops import transform as shapely_transform

from db import DATA_DIR, DB_PATH, get_dataset
from services.overlay_utils import export_utm_array_as_leaflet_png

GRID_RESOLUTION_M = 10.0
PIXEL_AREA_KM2 = (GRID_RESOLUTION_M * GRID_RESOLUTION_M) / 1_000_000.0  # 0.0001 km2

WORLDCOVER_CLASSES: dict[int, dict[str, Any]] = {
    10: {"name": "Tree cover / Forest", "group": "Forest", "color": "#15803d", "rgba": (21, 128, 61, 210)},
    20: {"name": "Shrubland", "group": "Shrubland", "color": "#65a30d", "rgba": (101, 163, 13, 195)},
    30: {"name": "Grassland", "group": "Grassland", "color": "#84cc16", "rgba": (132, 204, 22, 190)},
    40: {"name": "Cropland / Agriculture", "group": "Agriculture", "color": "#eab308", "rgba": (234, 179, 8, 205)},
    50: {"name": "Built-up", "group": "Built-up", "color": "#dc2626", "rgba": (220, 38, 38, 220)},
    60: {"name": "Bare / sparse", "group": "Bare / Open", "color": "#94a3b8", "rgba": (148, 163, 184, 190)},
    70: {"name": "Snow and ice", "group": "Water", "color": "#e2e8f0", "rgba": (226, 232, 240, 190)},
    80: {"name": "Water bodies", "group": "Water", "color": "#0284c7", "rgba": (2, 132, 199, 215)},
    90: {"name": "Herbaceous wetland", "group": "Water", "color": "#0d9488", "rgba": (13, 148, 136, 195)},
    95: {"name": "Mangroves", "group": "Forest", "color": "#059669", "rgba": (5, 150, 105, 205)},
    100: {"name": "Moss and lichen", "group": "Grassland", "color": "#bef264", "rgba": (190, 242, 100, 185)},
}

GROUP_COLORS: dict[str, str] = {
    "Built-up": "#dc2626",
    "Agriculture": "#eab308",
    "Forest": "#15803d",
    "Shrubland": "#65a30d",
    "Grassland": "#84cc16",
    "Bare / Open": "#94a3b8",
    "Water": "#0284c7",
}


def compute_aoi_utm_grid(aoi: dict[str, Any]) -> tuple[int, int, rasterio.Affine]:
    """Compute standardized 10m x 10m UTM grid dimensions and Affine transform."""
    uminx, uminy, umaxx, umaxy = aoi["utm_bounds"]
    width = max(10, int(round((umaxx - uminx) / GRID_RESOLUTION_M)))
    height = max(10, int(round((umaxy - uminy) / GRID_RESOLUTION_M)))
    transform = from_bounds(uminx, uminy, umaxx, umaxy, width, height)
    return width, height, transform


def _landcover_rgba(arr: np.ndarray) -> np.ndarray:
    """Convert WorldCover categorical array into transparent RGBA pixels."""
    rgba = np.zeros((arr.shape[0], arr.shape[1], 4), dtype=np.uint8)
    for code, meta in WORLDCOVER_CLASSES.items():
        mask = arr == code
        if np.any(mask):
            rgba[mask] = meta["rgba"]
    return rgba


def _align_dem_and_slope(
    aoi: dict[str, Any],
    width: int,
    height: int,
    utm_transform: rasterio.Affine,
    inside_poly: np.ndarray | None = None,
    db_path: Path = DB_PATH,
) -> dict[str, Any] | None:
    """Reproject Copernicus DEM to the 10m UTM grid and compute slope in degrees."""
    aoi_id = aoi["aoi_id"]
    elev_rec = get_dataset(aoi_id, "elevation", db_path=db_path)
    if not elev_rec or elev_rec.get("status") != "ready":
        return None
    dem_path = Path(elev_rec["file_path"])
    if not dem_path.is_file():
        return None

    dst_crs = f"EPSG:{aoi['utm_epsg']}"
    dem_utm = np.full((height, width), np.nan, dtype=np.float32)

    with rasterio.open(dem_path) as src:
        src_data = src.read(1).astype(np.float32)
        if src.nodata is not None:
            src_data = np.where(src_data == src.nodata, np.nan, src_data)
        reproject(
            source=src_data,
            destination=dem_utm,
            src_transform=src.transform,
            src_crs=src.crs,
            dst_transform=utm_transform,
            dst_crs=dst_crs,
            src_nodata=np.nan,
            dst_nodata=np.nan,
            resampling=Resampling.bilinear,
        )

    # Fill isolated edge NaNs cleanly before gradient calculation.
    valid_mask = ~np.isnan(dem_utm)
    if not np.any(valid_mask):
        return None
    fill_val = float(np.nanmedian(dem_utm))
    dem_filled = np.where(valid_mask, dem_utm, fill_val)

    dz_dy, dz_dx = np.gradient(dem_filled, GRID_RESOLUTION_M, GRID_RESOLUTION_M)
    slope_deg = np.degrees(np.arctan(np.hypot(dz_dx, dz_dy))).astype(np.float32)

    out_profile = {
        "driver": "GTiff",
        "height": height,
        "width": width,
        "count": 1,
        "dtype": "float32",
        "crs": dst_crs,
        "transform": utm_transform,
        "compress": "LZW",
        "nodata": -9999.0,
    }
    dem_out = DATA_DIR / "outputs" / f"{aoi_id}_dem_utm.tif"
    slope_out = DATA_DIR / "outputs" / f"{aoi_id}_slope_utm.tif"
    dem_out.parent.mkdir(parents=True, exist_ok=True)

    with rasterio.open(dem_out, "w", **out_profile) as dst:
        dst.write(np.where(valid_mask, dem_utm, -9999.0).astype(np.float32), 1)
    with rasterio.open(slope_out, "w", **out_profile) as dst:
        dst.write(slope_deg, 1)

    poly_sel = inside_poly if inside_poly is not None else np.ones((height, width), dtype=bool)
    dem_in = dem_utm[poly_sel]
    slope_in = slope_deg[poly_sel]
    return {
        "dem_utm_path": str(dem_out),
        "slope_utm_path": str(slope_out),
        "min_elevation_m": round(float(np.nanmin(dem_in)), 2) if np.any(~np.isnan(dem_in)) else 0.0,
        "max_elevation_m": round(float(np.nanmax(dem_in)), 2) if np.any(~np.isnan(dem_in)) else 0.0,
        "mean_elevation_m": round(float(np.nanmean(dem_in)), 2) if np.any(~np.isnan(dem_in)) else 0.0,
        "mean_slope_deg": round(float(np.mean(slope_in)), 2) if slope_in.size else 0.0,
        "max_slope_deg": round(float(np.max(slope_in)), 2) if slope_in.size else 0.0,
        "steep_area_pct": round(float(np.mean(slope_in > 20.0) * 100.0), 2) if slope_in.size else 0.0,
    }


def analyze_baseline_landuse(
    aoi: dict[str, Any], db_path: Path = DB_PATH
) -> dict[str, Any]:
    """Align WorldCover to 10m UTM grid, compute land-use stats, and render PNG overlay."""
    aoi_id = aoi["aoi_id"]
    lc_rec = get_dataset(aoi_id, "landcover", db_path=db_path)
    if not lc_rec or not Path(lc_rec["file_path"]).is_file():
        raise FileNotFoundError(
            "Baseline land-cover dataset has not been downloaded for this study area yet."
        )

    width, height, utm_transform = compute_aoi_utm_grid(aoi)
    dst_crs = f"EPSG:{aoi['utm_epsg']}"
    lc_utm = np.zeros((height, width), dtype=np.uint8)

    with rasterio.open(lc_rec["file_path"]) as src:
        reproject(
            source=rasterio.band(src, 1),
            destination=lc_utm,
            src_transform=src.transform,
            src_crs=src.crs,
            dst_transform=utm_transform,
            dst_crs=dst_crs,
            src_nodata=0,
            dst_nodata=0,
            resampling=Resampling.nearest,
        )

    # Rasterize exact confirmed AOI polygon on the 10m UTM grid so irregular polygons
    # only analyze pixels strictly inside the user's drawn boundary.
    aoi_geom_wgs84 = shape(aoi["geojson"]["features"][0]["geometry"])
    to_utm = Transformer.from_crs("EPSG:4326", dst_crs, always_xy=True).transform
    aoi_poly_utm = shapely_transform(to_utm, aoi_geom_wgs84)
    inside_poly = (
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
    if not np.any(inside_poly):
        inside_poly = (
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

    lc_utm = np.where(inside_poly, lc_utm, 0).astype(np.uint8)

    poly_mask_path = DATA_DIR / "outputs" / f"{aoi_id}_poly_mask_utm.tif"
    poly_mask_path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        poly_mask_path,
        "w",
        driver="GTiff",
        height=height,
        width=width,
        count=1,
        dtype="uint8",
        crs=dst_crs,
        transform=utm_transform,
        compress="LZW",
    ) as dst:
        dst.write(inside_poly.astype(np.uint8), 1)

    lc_utm_path = DATA_DIR / "outputs" / f"{aoi_id}_landcover_utm.tif"
    lc_utm_path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        lc_utm_path,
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
        dst.write(lc_utm, 1)

    inside_vals = lc_utm[inside_poly]
    total_pixels = int(inside_vals.size)
    classified_pixels = int(np.count_nonzero(inside_vals))
    total_area_km2 = round(total_pixels * PIXEL_AREA_KM2, 4)
    classified_area_km2 = round(classified_pixels * PIXEL_AREA_KM2, 4)
    unclassified_pixels = max(0, total_pixels - classified_pixels)
    unclassified_area_km2 = round(unclassified_pixels * PIXEL_AREA_KM2, 4)

    class_stats: list[dict[str, Any]] = []
    group_totals: dict[str, float] = {}

    unique_codes, counts = np.unique(inside_vals, return_counts=True)
    for code_val, px_count in zip(unique_codes, counts):
        code = int(code_val)
        px = int(px_count)
        area_km2 = round(px * PIXEL_AREA_KM2, 4)
        if code == 0:
            continue

        pct = round((px / max(1, classified_pixels)) * 100.0, 2)
        meta = WORLDCOVER_CLASSES.get(
            code,
            {"name": f"Class {code}", "group": "Other", "color": "#808080"},
        )
        class_stats.append(
            {
                "code": code,
                "name": meta["name"],
                "group": meta["group"],
                "color": meta["color"],
                "pixels": px,
                "area_km2": area_km2,
                "percent": pct,
            }
        )
        group_totals[meta["group"]] = round(
            group_totals.get(meta["group"], 0.0) + area_km2, 4
        )

    class_stats.sort(key=lambda item: item["area_km2"], reverse=True)
    grouped_summary = [
        {
            "group": grp,
            "area_km2": area,
            "percent": round((area / max(1e-9, classified_area_km2)) * 100.0, 2) if classified_area_km2 > 0 else 0.0,
            "color": GROUP_COLORS.get(grp, "#7f8c8d"),
        }
        for grp, area in sorted(group_totals.items(), key=lambda kv: kv[1], reverse=True)
    ]

    overlay_meta = export_utm_array_as_leaflet_png(
        lc_utm,
        utm_transform,
        aoi["utm_epsg"],
        _landcover_rgba,
        DATA_DIR / "outputs" / f"{aoi_id}_landcover.png",
        resampling=Resampling.nearest,
        src_nodata=0,
    )

    terrain_summary = _align_dem_and_slope(
        aoi, width, height, utm_transform, inside_poly=inside_poly, db_path=db_path
    )

    # Summarize vector layer counts from cached metadata.
    osm_summary: dict[str, int] = {}
    for layer in ("roads", "water", "buildings"):
        rec = get_dataset(aoi_id, layer, db_path=db_path)
        osm_summary[layer] = (
            int(rec["metadata"].get("feature_count", 0)) if rec else 0
        )

    lc_meta = lc_rec.get("metadata") or {}
    actual_baseline_year = int(lc_meta.get("baseline_year") or 2021)
    baseline_source = lc_meta.get("baseline_source") or "ESA WorldCover 2021 (10 m)"
    baseline_quality = {
        "baseline_year": actual_baseline_year,
        "baseline_source": baseline_source,
        "is_2026_validated": bool(lc_meta.get("is_2026_validated", actual_baseline_year == 2026)),
        "observation_dates": lc_meta.get("observation_dates") or [f"{actual_baseline_year}-01-01 to {actual_baseline_year}-12-31"],
        "resolution_m": lc_meta.get("resolution_m", 10.0),
        "cloud_cover_pct": lc_meta.get("cloud_cover_pct"),
        "valid_coverage_pct": lc_meta.get("valid_coverage_pct", round((classified_pixels / max(1, total_pixels)) * 100.0, 2)),
        "missing_pixels_pct": lc_meta.get("missing_pixels_pct", round(100.0 - (classified_pixels / max(1, total_pixels)) * 100.0, 2)),
        "mean_confidence": lc_meta.get("mean_confidence"),
        "fallback_reason": lc_meta.get("fallback_reason"),
        "cdse_check": lc_meta.get("cdse_check"),
    }

    return {
        "aoi_id": aoi_id,
        "baseline_year": actual_baseline_year,
        "baseline_source": baseline_source,
        "baseline_quality": baseline_quality,
        "grid_shape": [height, width],
        "resolution_m": GRID_RESOLUTION_M,
        "total_area_km2": total_area_km2,
        "classified_area_km2": round(classified_pixels * PIXEL_AREA_KM2, 4),
        "classes": class_stats,
        "groups": grouped_summary,
        "osm_counts": osm_summary,
        "terrain": terrain_summary,
        "overlay": {
            "url": f"/api/aoi/{aoi_id}/overlays/{overlay_meta['filename']}",
            "bounds": overlay_meta["leaflet_bounds"],
        },
        "legend": [
            {"code": k, "name": v["name"], "group": v["group"], "color": v["color"]}
            for k, v in WORLDCOVER_CLASSES.items()
        ],
    }


def load_aoi_vector_geojson(
    aoi: dict[str, Any],
    layer: str,
    max_features: int = 3000,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    """Load cached OSM GeoJSON clipped to the AOI bbox for crisp Leaflet rendering."""
    if layer not in ("roads", "water", "buildings"):
        raise ValueError("Vector layer must be one of: roads, water, buildings.")

    rec = get_dataset(aoi["aoi_id"], layer, db_path=db_path)
    if not rec or not Path(rec["file_path"]).is_file():
        return {"type": "FeatureCollection", "features": []}

    path = Path(rec["file_path"])
    if rec.get("status") == "empty":
        return json.loads(path.read_text(encoding="utf-8"))

    gdf = gpd.read_file(path)
    if gdf.empty:
        return {"type": "FeatureCollection", "features": []}

    aoi_poly = shape(aoi["geojson"]["features"][0]["geometry"])
    gdf = gpd.clip(gdf, aoi_poly)
    gdf = gdf[~gdf.geometry.is_empty & gdf.geometry.notnull()].copy()
    if gdf.empty:
        return {"type": "FeatureCollection", "features": []}

    # Prioritize major roads first if capped; cap dense building layers for browser smoothness.
    if layer == "roads" and len(gdf) > max_features:
        major_types = {"motorway", "trunk", "primary", "secondary", "tertiary", "residential"}
        major = gdf[gdf["highway"].isin(major_types)]
        gdf = major.head(max_features) if len(major) > 0 else gdf.head(max_features)
    elif len(gdf) > max_features:
        gdf = gdf.head(max_features)

    return json.loads(gdf.to_json())
