"""Deterministic, polygon-clipped, zoom-aware GIS symbol extraction from classified land-use rasters."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from pyproj import Transformer

from db import DATA_DIR, DB_PATH, get_dataset
from services.landuse_service import WORLDCOVER_CLASSES
from services.sentinel_baseline_service import _aoi_polygon_utm_mask
from services.suitability_service import WATER_PROTECTED_CODES

# Canonical frontend/backend symbol category keys & metadata
SYMBOL_CATEGORIES: dict[str, dict[str, Any]] = {
    "built_up_existing": {
        "key": "built_up_existing",
        "name": "Residential / Existing Built-up",
        "short": "Existing Built-up",
        "color": "#3b82f6",
        "summary_key": "built_up",
        "description": "Classified existing urban fabric & impervious built-up structures.",
    },
    "built_up_new": {
        "key": "built_up_new",
        "name": "Simulated Expansion (Built-up)",
        "short": "Simulated Expansion",
        "color": "#f97316",
        "summary_key": "built_up",
        "description": "Potential future development zone allocated by weighted GIS suitability.",
    },
    "agriculture": {
        "key": "agriculture",
        "name": "Agriculture / Cropland",
        "short": "Agriculture",
        "color": "#eab308",
        "summary_key": "agriculture",
        "description": "Cultivated agricultural fields and seasonal cropland.",
    },
    "forest": {
        "key": "forest",
        "name": "Forest / Tree Cover",
        "short": "Forest",
        "color": "#16a34a",
        "summary_key": "forest",
        "description": "Dense tree canopy, woodland, or coastal mangroves.",
    },
    "shrubland": {
        "key": "shrubland",
        "name": "Shrubland / Scrub",
        "short": "Shrubland",
        "color": "#ca8a04",
        "summary_key": "shrubland",
        "description": "Woody shrubs, dry deciduous scrub, and bushland.",
    },
    "grassland": {
        "key": "grassland",
        "name": "Grassland / Herbaceous",
        "short": "Grassland",
        "color": "#84cc16",
        "summary_key": "grassland",
        "description": "Herbaceous grassland, parkland, savanna, or moss/lichen.",
    },
    "water": {
        "key": "water",
        "name": "Water Bodies & Wetlands",
        "short": "Water",
        "color": "#0ea5e9",
        "summary_key": "water",
        "description": "Rivers, lakes, coastlines, wetlands, and protected water corridors.",
    },
    "bare": {
        "key": "bare",
        "name": "Bare / Open Land",
        "short": "Bare / Open",
        "color": "#94a3b8",
        "summary_key": "other",
        "description": "Bare soil, rock outcrops, sand, or open unbuilt terrain.",
    },
}

CAT_ORDER = (
    "nodata",
    "built_up_existing",
    "built_up_new",
    "agriculture",
    "forest",
    "shrubland",
    "grassland",
    "water",
    "bare",
)
CAT_TO_IDX = {key: idx for idx, key in enumerate(CAT_ORDER)}

# Vectorized lookup table mapping raw WorldCover / simulation raster codes -> category index 0..8
_CODE_LUT = np.zeros(256, dtype=np.uint8)
_CODE_LUT[10] = CAT_TO_IDX["forest"]
_CODE_LUT[95] = CAT_TO_IDX["forest"]
_CODE_LUT[20] = CAT_TO_IDX["shrubland"]
_CODE_LUT[30] = CAT_TO_IDX["grassland"]
_CODE_LUT[100] = CAT_TO_IDX["grassland"]
_CODE_LUT[40] = CAT_TO_IDX["agriculture"]
_CODE_LUT[50] = CAT_TO_IDX["built_up_existing"]
_CODE_LUT[51] = CAT_TO_IDX["built_up_new"]
_CODE_LUT[52] = CAT_TO_IDX["built_up_new"]
_CODE_LUT[53] = CAT_TO_IDX["built_up_new"]
_CODE_LUT[60] = CAT_TO_IDX["bare"]
_CODE_LUT[70] = CAT_TO_IDX["water"]
_CODE_LUT[80] = CAT_TO_IDX["water"]
_CODE_LUT[90] = CAT_TO_IDX["water"]


def _compute_legend_breakdown(cat_grid: np.ndarray, inside_poly: np.ndarray) -> tuple[list[dict[str, Any]], float]:
    """Compute exact km2 and % over valid classified pixels (+ separate unclassified/missing %)."""
    inside_cats = cat_grid[inside_poly]
    total_px = int(inside_cats.size)
    if total_px == 0:
        return [], 0.0
    pixel_area_km2 = 0.0001
    counts = np.bincount(inside_cats, minlength=len(CAT_ORDER))
    valid_px = max(0, total_px - int(counts[0]))
    missing_pct = round((int(counts[0]) / total_px) * 100.0, 2)
    items: list[dict[str, Any]] = []
    for idx in range(1, len(CAT_ORDER)):
        cnt = int(counts[idx])
        if cnt == 0:
            continue
        key = CAT_ORDER[idx]
        meta = SYMBOL_CATEGORIES[key]
        items.append(
            {
                "category": key,
                "name": meta["name"],
                "short": meta["short"],
                "color": meta["color"],
                "pixels": cnt,
                "area_km2": round(cnt * pixel_area_km2, 4),
                "percent": round((cnt / max(1, valid_px)) * 100.0, 2) if valid_px > 0 else 0.0,
            }
        )
    return items, missing_pct


def _zoom_to_target_count(zoom: int) -> tuple[str, int]:
    """Map Leaflet integer zoom level to deterministic LOD tier and maximum marker budget."""
    if zoom <= 11:
        return "low", 65
    if zoom <= 13:
        return "low-medium", 135
    if zoom == 14:
        return "medium", 215
    if zoom == 15:
        return "high", 310
    return "detail", 410


def _load_raster_pair_for_aoi(
    aoi: dict[str, Any],
    year: int | None = None,
    profile_key: str = "moderate",
    scenario_key: str | None = None,
    db_path: Path = DB_PATH,
) -> tuple[np.ndarray, np.ndarray | None, np.ndarray, rasterio.Affine, dict[str, Any]]:
    """Load exact aligned baseline and optional target/simulated UTM grids inside AOI polygon."""
    aoi_id = aoi["aoi_id"]
    lc_utm_path = DATA_DIR / "outputs" / f"{aoi_id}_landcover_utm.tif"
    poly_mask_path = DATA_DIR / "outputs" / f"{aoi_id}_poly_mask_utm.tif"
    urban_tif = DATA_DIR / "outputs" / f"{aoi_id}_existing_urban_utm.tif"

    if not lc_utm_path.is_file():
        raise FileNotFoundError(
            "Baseline classification raster not found for this polygon yet. Run assessment or simulation first."
        )

    with rasterio.open(lc_utm_path) as src:
        lc_utm = src.read(1)
        utm_transform = src.transform

    if poly_mask_path.is_file():
        with rasterio.open(poly_mask_path) as p_src:
            inside_poly = p_src.read(1) == 1
    else:
        inside_poly = _aoi_polygon_utm_mask(aoi, lc_utm.shape[1], lc_utm.shape[0], utm_transform)

    water_protected = np.isin(lc_utm, WATER_PROTECTED_CODES) | (lc_utm == 0)
    if urban_tif.is_file():
        with rasterio.open(urban_tif) as u_src:
            existing_urban = (u_src.read(1) == 1) & inside_poly
        baseline_grid = np.where(existing_urban & ~water_protected, 50, lc_utm)
    else:
        baseline_grid = lc_utm.copy()
    baseline_grid = np.where(inside_poly, baseline_grid, 0).astype(np.uint8)

    sim_grid: np.ndarray | None = None
    if year is not None:
        if scenario_key:
            cand = DATA_DIR / "outputs" / f"{aoi_id}_future_{scenario_key.strip().lower()}_{year}_utm.tif"
        else:
            cand = DATA_DIR / "outputs" / f"{aoi_id}_predict_{year}_{profile_key.strip().lower()}_utm.tif"
        if cand.is_file():
            with rasterio.open(cand) as s_src:
                raw_sim = s_src.read(1)
            if raw_sim.shape == baseline_grid.shape:
                sim_grid = np.where(inside_poly, raw_sim, 0).astype(np.uint8)

    lc_rec = get_dataset(aoi_id, "landcover", db_path=db_path) or {}
    lc_meta = lc_rec.get("metadata") or {}
    actual_baseline_year = int(lc_meta.get("baseline_year") or 2021)
    baseline_source = str(lc_meta.get("baseline_source") or f"Observed Land Cover ({actual_baseline_year})")

    meta = {
        "baseline_year": actual_baseline_year,
        "baseline_source": baseline_source,
        "target_year": year if sim_grid is not None else actual_baseline_year,
        "has_simulation": sim_grid is not None,
    }
    return baseline_grid, sim_grid, inside_poly, utm_transform, meta


def generate_landuse_symbols(
    aoi: dict[str, Any],
    zoom: int = 14,
    year: int | None = None,
    profile_key: str = "moderate",
    scenario_key: str | None = None,
    bbox_wgs84: tuple[float, float, float, float] | None = None,
    active_view_mode: str = "future",
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    """Extract deterministic, zoom-scaled, non-overlapping SVG symbol markers strictly from raster cells."""
    baseline_grid, sim_grid, inside_poly, utm_transform, meta = _load_raster_pair_for_aoi(
        aoi=aoi,
        year=year,
        profile_key=profile_key,
        scenario_key=scenario_key,
        db_path=db_path,
    )

    h, w = baseline_grid.shape
    src_crs = f"EPSG:{aoi['utm_epsg']}"

    # Determine pixel slice intersected by viewport bbox (if provided) for high-zoom large polygons
    r0, r1, c0, c1 = 0, h, 0, w
    if bbox_wgs84 is not None:
        west, south, east, north = bbox_wgs84
        to_utm = Transformer.from_crs("EPSG:4326", src_crs, always_xy=True)
        ux0, uy0 = to_utm.transform(west, south)
        ux1, uy1 = to_utm.transform(east, north)
        uminx, umaxy = min(ux0, ux1), max(uy0, uy1)
        umaxx, uminy = max(ux0, ux1), min(uy0, uy1)

        inv_t = ~utm_transform
        px0, py0 = inv_t * (uminx, umaxy)
        px1, py1 = inv_t * (umaxx, uminy)
        c0 = max(0, int(math.floor(min(px0, px1))))
        c1 = min(w, int(math.ceil(max(px0, px1))))
        r0 = max(0, int(math.floor(min(py0, py1))))
        r1 = min(h, int(math.ceil(max(py0, py1))))
        if r1 <= r0 or c1 <= c0:
            r0, r1, c0, c1 = 0, h, 0, w

    view_mode = active_view_mode.strip().lower()
    if view_mode not in ("baseline", "future", "compare") or sim_grid is None:
        if view_mode != "baseline" and sim_grid is None:
            view_mode = "baseline"

    # Choose primary grid driving symbol placement based on active layer
    primary_raw = baseline_grid if view_mode == "baseline" else (sim_grid if sim_grid is not None else baseline_grid)
    primary_cat = _CODE_LUT[primary_raw]
    base_cat = _CODE_LUT[baseline_grid]
    sim_cat = _CODE_LUT[sim_grid] if sim_grid is not None else base_cat

    sub_poly = inside_poly[r0:r1, c0:c1]
    sub_cat = primary_cat[r0:r1, c0:c1]
    sub_valid = sub_poly & (sub_cat > 0)
    valid_px = int(np.count_nonzero(sub_valid))

    baseline_legend, base_missing_pct = _compute_legend_breakdown(base_cat, inside_poly)
    if sim_grid is not None:
        future_legend, fut_missing_pct = _compute_legend_breakdown(sim_cat, inside_poly)
    else:
        future_legend, fut_missing_pct = baseline_legend, base_missing_pct
    legend_items = baseline_legend if view_mode == "baseline" else future_legend
    aoi_missing_pct = base_missing_pct if view_mode == "baseline" else fut_missing_pct

    lod_label, target_budget = _zoom_to_target_count(zoom)
    if valid_px == 0:
        return {
            "aoi_id": aoi["aoi_id"],
            "zoom": zoom,
            "lod": lod_label,
            "view_mode": view_mode,
            "grid_spacing_m": 0.0,
            "valid_pixels_in_view": 0,
            "missing_pixels_skipped": int(np.count_nonzero(sub_poly & (sub_cat == 0))),
            "aoi_missing_pct": aoi_missing_pct,
            "total_symbols": 0,
            **meta,
            "legend_items": legend_items,
            "baseline_legend": baseline_legend,
            "future_legend": future_legend,
            "symbols": [],
        }

    # Block stride in 10m pixels calibrated cleanly to visible polygon area & Leaflet zoom
    block_px = max(2, int(round(math.sqrt(valid_px / max(1, target_budget)))))
    # Keep minimum stride at >= 20m even zoomed way in so SVG icons do not stack on neighboring 10m pixels
    block_px = min(block_px, max(4, min(r1 - r0, c1 - c0)))
    block_area = block_px * block_px
    min_valid_in_block = max(1, int(math.ceil(0.15 * block_area)))

    to_wgs = Transformer.from_crs(src_crs, "EPSG:4326", always_xy=True)

    # Pre-collect block sample pixel coordinates & properties in projected UTM, then batch transform to WGS84
    sampled_rows: list[int] = []
    sampled_cols: list[int] = []
    sampled_records: list[dict[str, Any]] = []

    sub_h = r1 - r0
    sub_w = c1 - c0
    half_shift = block_px // 2

    row_idx = 0
    for br in range(0, sub_h, block_px):
        br_end = min(sub_h, br + block_px)
        col_offset = (row_idx % 2) * half_shift
        for bc in range(0, sub_w, block_px):
            bc_shift = bc + col_offset
            if bc_shift >= sub_w:
                continue
            bc_end = min(sub_w, bc_shift + block_px)

            blk_valid = sub_valid[br:br_end, bc_shift:bc_end]
            n_val = int(np.count_nonzero(blk_valid))
            if n_val < min_valid_in_block:
                continue

            blk_cats = sub_cat[br:br_end, bc_shift:bc_end][blk_valid]
            counts = np.bincount(blk_cats, minlength=len(CAT_ORDER))
            counts[0] = 0

            chosen_idx = int(np.argmax(counts))
            # Mildly preserve coherent newly developed fronts (cat 2) if >= 30% of valid cells in block
            new_idx = CAT_TO_IDX["built_up_new"]
            if counts[new_idx] >= max(2, int(0.30 * n_val)):
                chosen_idx = new_idx

            if chosen_idx == 0 or counts[chosen_idx] == 0:
                continue

            # Snap strictly to a real classified pixel of `chosen_idx` inside the polygon closest to block center
            match_mask = blk_valid & (sub_cat[br:br_end, bc_shift:bc_end] == chosen_idx)
            mr, mc = np.nonzero(match_mask)
            if mr.size == 0:
                continue
            center_r = float(np.mean(mr))
            center_c = float(np.mean(mc))
            best_pos = int(np.argmin((mr - center_r) ** 2 + (mc - center_c) ** 2))

            abs_r = r0 + br + int(mr[best_pos])
            abs_c = c0 + bc_shift + int(mc[best_pos])

            raw_b_code = int(baseline_grid[abs_r, abs_c])
            raw_s_code = int(sim_grid[abs_r, abs_c]) if sim_grid is not None else raw_b_code
            b_key = CAT_ORDER[int(base_cat[abs_r, abs_c])]
            s_key = CAT_ORDER[int(sim_cat[abs_r, abs_c])]
            share_pct = round((int(counts[chosen_idx]) / n_val) * 100.0, 1)

            sampled_rows.append(abs_r)
            sampled_cols.append(abs_c)
            sampled_records.append(
                {
                    "id": f"sym_{abs_r}_{abs_c}",
                    "baseline_category": b_key,
                    "baseline_code": raw_b_code,
                    "baseline_label": SYMBOL_CATEGORIES.get(b_key, {}).get("name", b_key),
                    "sim_category": s_key,
                    "sim_code": raw_s_code,
                    "sim_label": SYMBOL_CATEGORIES.get(s_key, {}).get("name", s_key),
                    "changed": b_key != s_key,
                    "is_new_expansion": s_key == "built_up_new",
                    "block_share_pct": share_pct,
                    "block_valid_pixels": n_val,
                }
            )
        row_idx += 1

    symbols_out: list[dict[str, Any]] = []
    if sampled_rows:
        xs, ys = rasterio.transform.xy(utm_transform, sampled_rows, sampled_cols, offset="center")
        lons, lats = to_wgs.transform(xs, ys)
        for rec, lon, lat in zip(sampled_records, lons, lats):
            rec["lat"] = round(float(lat), 6)
            rec["lon"] = round(float(lon), 6)
            symbols_out.append(rec)

    missing_skipped = int(np.count_nonzero(sub_poly & (sub_cat == 0)))
    return {
        "aoi_id": aoi["aoi_id"],
        "zoom": zoom,
        "lod": lod_label,
        "view_mode": view_mode,
        "grid_spacing_m": round(block_px * 10.0, 1),
        "valid_pixels_in_view": valid_px,
        "missing_pixels_skipped": missing_skipped,
        "aoi_missing_pct": aoi_missing_pct,
        "total_symbols": len(symbols_out),
        **meta,
        "legend_items": legend_items,
        "baseline_legend": baseline_legend,
        "future_legend": future_legend,
        "symbols": symbols_out,
    }


def inspect_classification_point(
    aoi: dict[str, Any],
    lat: float,
    lon: float,
    year: int | None = None,
    profile_key: str = "moderate",
    scenario_key: str | None = None,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    """Return exact observed and simulated raster classification details at a clicked coordinate."""
    baseline_grid, sim_grid, inside_poly, utm_transform, meta = _load_raster_pair_for_aoi(
        aoi=aoi,
        year=year,
        profile_key=profile_key,
        scenario_key=scenario_key,
        db_path=db_path,
    )
    src_crs = f"EPSG:{aoi['utm_epsg']}"
    to_utm = Transformer.from_crs("EPSG:4326", src_crs, always_xy=True)
    ux, uy = to_utm.transform(lon, lat)
    row, col = rasterio.transform.rowcol(utm_transform, ux, uy)

    h, w = baseline_grid.shape
    if row < 0 or row >= h or col < 0 or col >= w or not bool(inside_poly[row, col]):
        return {
            "inside_polygon": False,
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "message": "Clicked location is outside the confirmed study polygon.",
        }

    b_code = int(baseline_grid[row, col])
    if b_code == 0 and (sim_grid is None or int(sim_grid[row, col]) == 0):
        return {
            "inside_polygon": True,
            "missing_data": True,
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "message": "No valid satellite classification observation at this pixel (cloud mask or no-data gap).",
        }

    s_code = int(sim_grid[row, col]) if sim_grid is not None else b_code
    b_cat = CAT_ORDER[int(_CODE_LUT[b_code])]
    s_cat = CAT_ORDER[int(_CODE_LUT[s_code])]

    wc_base_name = WORLDCOVER_CLASSES.get(b_code, {}).get("name", f"Class {b_code}")
    wc_sim_name = (
        "Simulated Newly Developed Urban Cell"
        if s_code in (51, 52, 53)
        else WORLDCOVER_CLASSES.get(s_code, {}).get("name", f"Class {s_code}")
    )

    return {
        "inside_polygon": True,
        "missing_data": False,
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "utm_epsg": aoi["utm_epsg"],
        "baseline_year": meta["baseline_year"],
        "baseline_source": meta["baseline_source"],
        "baseline_category": b_cat,
        "baseline_label": SYMBOL_CATEGORIES.get(b_cat, {}).get("name", wc_base_name),
        "baseline_raw_code": b_code,
        "baseline_raw_name": wc_base_name,
        "target_year": meta["target_year"],
        "has_simulation": meta["has_simulation"],
        "sim_category": s_cat,
        "sim_label": SYMBOL_CATEGORIES.get(s_cat, {}).get("name", wc_sim_name),
        "sim_raw_code": s_code,
        "sim_raw_name": wc_sim_name,
        "changed": b_cat != s_cat,
        "is_new_expansion": s_cat == "built_up_new",
    }
