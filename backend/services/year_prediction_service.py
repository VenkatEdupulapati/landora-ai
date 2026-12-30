"""Single-year (2031..2076) polygon-clipped urban growth prediction anchored to validated 2026-preferred baseline."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from rasterio.warp import Resampling, reproject

from db import DATA_DIR, DB_PATH, save_future_simulation, upsert_aoi
from services.aoi_service import create_polygon_aoi
from services.data_fetcher import fetch_all_aoi_datasets, fetch_historical_glc_fcs30d
from services.landuse_service import (
    PIXEL_AREA_KM2,
    WORLDCOVER_CLASSES,
    analyze_baseline_landuse,
)
from services.overlay_utils import export_utm_array_as_leaflet_png
from services.simulation_service import _allocate_scenario_pixels
from services.suitability_service import WATER_PROTECTED_CODES, compute_suitability
from services.symbol_service import generate_landuse_symbols
from services.validation_service import validate_prediction_integrity

PREFERRED_BASELINE_YEAR = 2026
FUTURE_STEP_YEARS = (2031, 2036, 2041, 2046, 2051, 2056, 2061, 2066, 2071, 2076)
HISTORICAL_YEARS = (2014, 2016, 2019)
ALL_SUPPORTED_YEARS = (*HISTORICAL_YEARS, 2021, 2026, *FUTURE_STEP_YEARS)

GROWTH_PROFILE_RATES: dict[str, tuple[str, float]] = {
    "low": ("Low Growth", 1.0),
    "moderate": ("Moderate Growth", 2.0),
    "high": ("High Growth", 3.5),
}

PREDICTION_COLORS: dict[int, tuple[int, int, int, int]] = {
    50: (185, 28, 28, 220),   # Existing Built-up (deep crimson red)
    51: (239, 68, 68, 240),   # Simulated Newly Developed Urban (vivid scarlet red)
}

GLC_FCS30D_TO_WORLDCOVER: dict[int, int] = {
    10: 40, 11: 40, 12: 40, 20: 40,
    51: 10, 52: 10, 61: 10, 62: 10, 71: 10, 72: 10, 81: 10, 82: 10, 91: 10, 92: 10,
    120: 20, 121: 20, 122: 20, 152: 20,
    130: 30, 150: 30, 153: 30,
    140: 100,
    181: 90, 182: 90, 183: 90, 186: 90, 187: 90,
    185: 95,
    184: 60, 200: 60, 201: 60, 202: 60,
    190: 50,
    210: 80,
    220: 70,
}

SIMULATION_DISCLAIMER = (
    "Simulated outputs are exploratory scenario-based GIS suitability projections constrained by roads, "
    "existing built-up proximity, terrain slope, water protection buffers, and user-configured growth assumptions. "
    "They are not guaranteed predictions of future urban development."
)


def get_year_options(baseline_year: int = PREFERRED_BASELINE_YEAR) -> list[dict[str, Any]]:
    """Return Section 6 future target years (2031..2076) with horizons relative to baseline_year."""
    return [
        {
            "year": yr,
            "label": f"{yr} — Simulated Future (+{yr - baseline_year} yrs from {baseline_year})",
            "category": "future",
            "horizon_years": yr - baseline_year,
            "requires_local_data": False,
        }
        for yr in FUTURE_STEP_YEARS
    ]


def _prediction_rgba(arr: np.ndarray) -> np.ndarray:
    rgba = np.zeros((arr.shape[0], arr.shape[1], 4), dtype=np.uint8)
    for code, meta in WORLDCOVER_CLASSES.items():
        if code == 50:
            continue
        mask = arr == code
        if np.any(mask):
            rgba[mask] = meta["rgba"]
    for code, color in PREDICTION_COLORS.items():
        mask = arr == code
        if np.any(mask):
            rgba[mask] = color
    return rgba


def _compute_five_category_summary(
    grid: np.ndarray,
    inside_poly: np.ndarray,
) -> dict[str, Any]:
    """Compute valid land-use areas (km2) and % strictly over valid classified area, with Unclassified separated."""
    vals = grid[inside_poly]
    total_px = int(vals.size)
    total_km2 = round(total_px * PIXEL_AREA_KM2, 4)
    unclassified_px = int(np.count_nonzero(vals == 0))
    valid_px = max(0, total_px - unclassified_px)
    valid_km2 = round(valid_px * PIXEL_AREA_KM2, 4)
    unclassified_km2 = round(unclassified_px * PIXEL_AREA_KM2, 4)
    unclassified_pct = round((unclassified_px / max(1, total_px)) * 100.0, 2)

    built_px = int(np.count_nonzero(np.isin(vals, (50, 51))))
    forest_px = int(np.count_nonzero(np.isin(vals, (10, 95))))
    shrub_px = int(np.count_nonzero(vals == 20))
    grass_px = int(np.count_nonzero(np.isin(vals, (30, 100))))
    agri_px = int(np.count_nonzero(vals == 40))
    water_px = int(np.count_nonzero(np.isin(vals, (70, 80, 90))))
    bare_px = max(0, valid_px - (built_px + forest_px + shrub_px + grass_px + agri_px + water_px))

    def _entry(label: str, key: str, px: int, color: str) -> dict[str, Any]:
        km2 = round(px * PIXEL_AREA_KM2, 4)
        pct = round((px / valid_px) * 100.0, 2) if valid_px > 0 else 0.0
        return {"key": key, "label": label, "area_km2": km2, "percent": pct, "color": color}

    categories = [
        _entry("Built-up", "built_up", built_px, "#dc2626"),
        _entry("Forest", "forest", forest_px, "#15803d"),
        _entry("Shrubland", "shrubland", shrub_px, "#65a30d"),
        _entry("Grassland", "grassland", grass_px, "#84cc16"),
        _entry("Agriculture", "agriculture", agri_px, "#eab308"),
        _entry("Water", "water", water_px, "#0284c7"),
        _entry("Bare / Open", "bare", bare_px, "#94a3b8"),
    ]
    by_key = {c["key"]: c for c in categories}
    # Aggregate natural vegetation rollup helper (does not inflate categories list sum!)
    veg_px = forest_px + shrub_px + grass_px
    by_key["vegetation"] = _entry("Vegetation (Combined)", "vegetation", veg_px, "#16a34a")
    by_key["other"] = by_key["bare"]
    return {
        "total_area_km2": total_km2,
        "valid_classified_km2": valid_km2,
        "unclassified": {
            "area_km2": unclassified_km2,
            "percent_of_polygon": unclassified_pct,
            "pixels": unclassified_px,
        },
        "categories": categories,
        "by_key": by_key,
    }


def _load_harmonized_historical_grid(
    aoi: dict[str, Any],
    year: int,
    dst_shape: tuple[int, int],
    utm_transform: rasterio.Affine,
    dst_crs: Any,
    inside_poly: np.ndarray,
    db_path: Path,
) -> tuple[np.ndarray, dict[str, Any]]:
    hist_rec = fetch_historical_glc_fcs30d(aoi, year=year, db_path=db_path)
    raw_hist = np.zeros(dst_shape, dtype=np.uint8)
    with rasterio.open(hist_rec["file_path"]) as src:
        reproject(
            source=rasterio.band(src, 1),
            destination=raw_hist,
            src_transform=src.transform,
            src_crs=src.crs,
            dst_transform=utm_transform,
            dst_crs=dst_crs,
            src_nodata=0,
            dst_nodata=0,
            resampling=Resampling.nearest,
        )
    lut = np.zeros(256, dtype=np.uint8)
    for glc_code, wc_code in GLC_FCS30D_TO_WORLDCOVER.items():
        lut[glc_code] = wc_code
    return np.where(inside_poly, lut[raw_hist], 0).astype(np.uint8), hist_rec


def run_single_year_prediction(
    aoi: dict[str, Any],
    year: int,
    growth_profile: str = "moderate",
    annual_growth_rate_pct: float | None = None,
    neighborhood_weight: float = 0.22,
    weights_cfg: dict[str, Any] | None = None,
    include_dem: bool = True,
    include_buildings: bool = True,
    db_path: Path = DB_PATH,
    precomputed_ds: dict[str, Any] | None = None,
    precomputed_landuse: dict[str, Any] | None = None,
    precomputed_suitability: dict[str, Any] | None = None,
    sim_id: str | None = None,
    stage_callback: Any | None = None,
) -> dict[str, Any]:
    """Run polygon-clipped GIS urban growth simulation anchored to the AOI's actual validated baseline year."""
    if year not in ALL_SUPPORTED_YEARS:
        raise ValueError(
            f"Unsupported target year '{year}'. Choose one of: {list(FUTURE_STEP_YEARS)}."
        )

    upsert_aoi(aoi, db_path=db_path)
    aoi_id = aoi["aoi_id"]

    # Step 1: Assess 2026 preferred baseline (Sentinel-2 composite) or latest reliable fallback.
    ds_res = (
        precomputed_ds
        if precomputed_ds is not None
        else fetch_all_aoi_datasets(
            aoi,
            include_dem=include_dem,
            include_buildings=include_buildings,
            force_refresh=False,
            db_path=db_path,
        )
    )
    landuse_res = (
        precomputed_landuse
        if precomputed_landuse is not None
        else analyze_baseline_landuse(aoi, db_path=db_path)
    )
    actual_baseline_year = int(landuse_res["baseline_year"])
    baseline_source = landuse_res["baseline_source"]
    baseline_quality = landuse_res["baseline_quality"]

    # Step 2: Weighted GIS suitability strictly inside confirmed polygon.
    suitability_res = (
        precomputed_suitability
        if precomputed_suitability is not None
        else compute_suitability(aoi, weights_cfg=weights_cfg, db_path=db_path)
    )

    lc_utm_path = DATA_DIR / "outputs" / f"{aoi_id}_landcover_utm.tif"
    poly_mask_path = DATA_DIR / "outputs" / f"{aoi_id}_poly_mask_utm.tif"
    suit_tif = DATA_DIR / "outputs" / f"{aoi_id}_suitability_utm.tif"
    dev_tif = DATA_DIR / "outputs" / f"{aoi_id}_developable_utm.tif"
    urban_tif = DATA_DIR / "outputs" / f"{aoi_id}_existing_urban_utm.tif"

    with rasterio.open(lc_utm_path) as lc_src:
        lc_utm = lc_src.read(1)
        utm_transform = lc_src.transform
        dst_crs = lc_src.crs
    with rasterio.open(poly_mask_path) as p_src:
        inside_poly = p_src.read(1) == 1
    with rasterio.open(suit_tif) as s_src:
        suit_raw = s_src.read(1)
        suitability = np.where(suit_raw >= 0.0, suit_raw, 0.0).astype(np.float32)
    with rasterio.open(dev_tif) as d_src:
        developable_mask = (d_src.read(1) == 1) & inside_poly
    with rasterio.open(urban_tif) as u_src:
        existing_urban_mask = (u_src.read(1) == 1) & inside_poly

    water_protected = np.isin(lc_utm, WATER_PROTECTED_CODES) | (lc_utm == 0)
    effective_urban_base = existing_urban_mask & ~water_protected & inside_poly
    baseline_grid = np.where(effective_urban_base, 50, lc_utm)
    baseline_grid = np.where(inside_poly, baseline_grid, 0).astype(np.uint8)

    baseline_summary = _compute_five_category_summary(baseline_grid, inside_poly)
    base_built_km2 = baseline_summary["by_key"]["built_up"]["area_km2"]
    base_agri_km2 = baseline_summary["by_key"]["agriculture"]["area_km2"]
    base_veg_km2 = baseline_summary["by_key"]["vegetation"]["area_km2"]
    base_water_km2 = baseline_summary["by_key"]["water"]["area_km2"]

    profile_key = growth_profile.strip().lower()
    if profile_key not in GROWTH_PROFILE_RATES:
        profile_key = "moderate"
    profile_label, default_rate = GROWTH_PROFILE_RATES[profile_key]
    used_rate = float(annual_growth_rate_pct) if annual_growth_rate_pct is not None else default_rate

    horizon_years = year - actual_baseline_year
    prediction_id = sim_id or f"pred_{uuid.uuid4().hex[:10]}"

    if year in HISTORICAL_YEARS:
        sim_grid, hist_rec = _load_harmonized_historical_grid(
            aoi, year=year, dst_shape=lc_utm.shape, utm_transform=utm_transform, dst_crs=dst_crs, inside_poly=inside_poly, db_path=db_path
        )
        ds_res["datasets"][f"historical_{year}"] = hist_rec
        new_urban_mask = np.zeros_like(inside_poly, dtype=bool)
        is_simulated = False
        year_classification = "observed_historical"
        year_label = f"Observed Historical Land Cover ({year} — GLC_FCS30D 30m)"
        capped = False
        cumulative_target_pct = 0.0

        overlay_meta = export_utm_array_as_leaflet_png(
            sim_grid, utm_transform, aoi["utm_epsg"], _prediction_rgba,
            DATA_DIR / "outputs" / f"{aoi_id}_historical_{year}.png", resampling=Resampling.nearest, src_nodata=0
        )
        overlay_info = {"url": f"/api/aoi/{aoi_id}/overlays/{overlay_meta['filename']}", "bounds": overlay_meta["leaflet_bounds"]}

    elif year <= actual_baseline_year:
        sim_grid = baseline_grid.copy()
        new_urban_mask = np.zeros_like(inside_poly, dtype=bool)
        is_simulated = False
        year_classification = "observed_baseline"
        year_label = f"Observed Baseline ({actual_baseline_year} — {baseline_source})"
        capped = False
        overlay_info = landuse_res["overlay"]
        cumulative_target_pct = 0.0
    else:
        is_simulated = True
        year_classification = "future_simulation"
        year_label = f"Scenario Simulation for {year} (+{horizon_years} yrs from {actual_baseline_year} baseline)"

        existing_px = int(np.count_nonzero(effective_urban_base))
        # Constrain growth to eligible suitable land; protect dense forest unless high suitability (>= 0.45)
        eligible_mask = developable_mask & (suitability >= 0.30) & ((lc_utm != 10) | (suitability >= 0.45))
        developable_px = int(np.count_nonzero(eligible_mask))

        roads_meta = (ds_res.get("datasets", {}).get("roads") or {}).get("metadata") or {}
        roads_count = int(roads_meta.get("feature_count", 0))
        no_urban_infrastructure = existing_px < 10 and roads_count == 0

        current_urban = effective_urban_base.copy()
        remaining_dev = eligible_mask.copy()
        new_urban_mask = np.zeros_like(inside_poly, dtype=bool)
        cumulative_added_px = 0
        capped = False

        if no_urban_infrastructure or developable_px == 0:
            cumulative_target_pct = 0.0
        else:
            anchor_px = max(existing_px, int(developable_px * 0.08))
            step_years = list(range(actual_baseline_year + 5, year, 5))
            if not step_years or step_years[-1] != year:
                step_years.append(year)

            for step_yr in step_years:
                elapsed = max(1, step_yr - actual_baseline_year)
                cum_frac = ((1.0 + (used_rate / 100.0)) ** elapsed) - 1.0
                desired_cum_px = min(developable_px, max(1, int(round(anchor_px * cum_frac))))
                if desired_cum_px >= developable_px and developable_px > 0:
                    capped = True
                delta_px = max(0, desired_cum_px - cumulative_added_px)
                step_added = _allocate_scenario_pixels(
                    suitability=suitability,
                    developable_mask=remaining_dev,
                    existing_urban_mask=current_urban,
                    target_new_pixels=delta_px,
                    neighborhood_weight=neighborhood_weight,
                    steps=4,
                )
                new_urban_mask |= step_added
                current_urban |= step_added
                remaining_dev &= ~step_added
                cumulative_added_px += int(np.count_nonzero(step_added))

            cumulative_target_pct = round((((1.0 + (used_rate / 100.0)) ** max(1, horizon_years)) - 1.0) * 100.0, 2)
        sim_grid = baseline_grid.copy()
        sim_grid[new_urban_mask] = 51
        sim_grid = np.where(inside_poly, sim_grid, 0).astype(np.uint8)

        out_tif = DATA_DIR / "outputs" / f"{aoi_id}_predict_{year}_{profile_key}_utm.tif"
        with rasterio.open(
            out_tif, "w", driver="GTiff", height=sim_grid.shape[0], width=sim_grid.shape[1], count=1, dtype="uint8",
            crs=dst_crs, transform=utm_transform, compress="LZW", nodata=0
        ) as dst:
            dst.write(sim_grid, 1)

        overlay_meta = export_utm_array_as_leaflet_png(
            sim_grid, utm_transform, aoi["utm_epsg"], _prediction_rgba,
            DATA_DIR / "outputs" / f"{aoi_id}_predict_{year}_{profile_key}_{prediction_id[-6:]}.png",
            resampling=Resampling.nearest, src_nodata=0,
        )
        overlay_info = {"url": f"/api/aoi/{aoi_id}/overlays/{overlay_meta['filename']}", "bounds": overlay_meta["leaflet_bounds"]}

    if stage_callback is not None:
        stage_callback("generating_results", 91, "Generating maps, symbol layers, and validation checks...")

    predicted_summary = _compute_five_category_summary(sim_grid, inside_poly)
    pred_built_km2 = predicted_summary["by_key"]["built_up"]["area_km2"]
    pred_agri_km2 = predicted_summary["by_key"]["agriculture"]["area_km2"]
    pred_veg_km2 = predicted_summary["by_key"]["vegetation"]["area_km2"]
    pred_water_km2 = predicted_summary["by_key"]["water"]["area_km2"]

    newly_developed_km2 = round(int(np.count_nonzero(new_urban_mask)) * PIXEL_AREA_KM2, 4)
    if year in HISTORICAL_YEARS:
        observed_growth_km2 = round(base_built_km2 - pred_built_km2, 4)
        newly_developed_km2 = observed_growth_km2
        pct_increase = round((observed_growth_km2 / pred_built_km2) * 100.0, 2) if pred_built_km2 > 0 else 0.0
        obs_mask = (sim_grid != 50) & (baseline_grid == 50) & inside_poly
        conv_codes, conv_counts = np.unique(sim_grid[obs_mask], return_counts=True) if np.any(obs_mask) else ([], [])
        loss_by_code = {int(c): round(int(cnt) * PIXEL_AREA_KM2, 4) for c, cnt in zip(conv_codes, conv_counts)}
        conv_total = round(sum(loss_by_code.values()), 4)
    else:
        pct_increase = round((newly_developed_km2 / base_built_km2) * 100.0, 2) if base_built_km2 > 0 else 0.0
        conv_codes, conv_counts = np.unique(baseline_grid[new_urban_mask], return_counts=True) if np.any(new_urban_mask) else ([], [])
        loss_by_code = {int(c): round(int(cnt) * PIXEL_AREA_KM2, 4) for c, cnt in zip(conv_codes, conv_counts)}
        conv_total = newly_developed_km2

    agri_to_built = loss_by_code.get(40, 0.0)
    veg_to_built = round(sum(loss_by_code.get(k, 0.0) for k in (10, 20, 30, 95, 100)), 4)
    other_to_built = round(max(0.0, conv_total - agri_to_built - veg_to_built), 4)

    transitions = [
        {
            "from_code": code,
            "from_class": WORLDCOVER_CLASSES.get(code, {"name": f"Class {code}"})["name"],
            "to_class": "Built-up",
            "area_km2": km2,
            "share_of_new_growth_pct": round((km2 / conv_total) * 100.0, 2) if conv_total > 0 else 0.0,
            "color": WORLDCOVER_CLASSES.get(code, {"color": "#94a3b8"})["color"],
        }
        for code, km2 in sorted(loss_by_code.items(), key=lambda kv: kv[1], reverse=True)
    ]

    # Full 7x7 raster pixel-to-pixel Land-Use Transition Matrix (including persistence diagonal).
    tm_meta = [
        ("built_up", "Built-up", "#dc2626"),
        ("forest", "Forest", "#15803d"),
        ("shrubland", "Shrubland", "#65a30d"),
        ("grassland", "Grassland", "#84cc16"),
        ("agriculture", "Agriculture", "#eab308"),
        ("water", "Water", "#0284c7"),
        ("bare", "Bare / Open", "#94a3b8"),
    ]
    code_to_tm_idx = np.full(256, 6, dtype=np.int32)
    code_to_tm_idx[0] = -1
    for c in (50, 51):
        code_to_tm_idx[c] = 0
    for c in (10, 95):
        code_to_tm_idx[c] = 1
    code_to_tm_idx[20] = 2
    for c in (30, 100):
        code_to_tm_idx[c] = 3
    code_to_tm_idx[40] = 4
    for c in (70, 80, 90):
        code_to_tm_idx[c] = 5

    tm_valid = inside_poly & (baseline_grid > 0) & (sim_grid > 0)
    n_tm_classes = len(tm_meta)
    mat_counts = np.zeros((n_tm_classes, n_tm_classes), dtype=np.int64)
    if np.any(tm_valid):
        f_idx = code_to_tm_idx[baseline_grid[tm_valid]]
        t_idx = code_to_tm_idx[sim_grid[tm_valid]]
        keep_tm = (f_idx >= 0) & (t_idx >= 0)
        if np.any(keep_tm):
            pair_codes = (f_idx[keep_tm] * n_tm_classes) + t_idx[keep_tm]
            mat_counts = np.bincount(pair_codes, minlength=n_tm_classes * n_tm_classes).reshape(
                (n_tm_classes, n_tm_classes)
            )

    valid_km2_total = round(int(np.sum(mat_counts)) * PIXEL_AREA_KM2, 4)
    matrix_km2 = [
        [round(int(mat_counts[r, c]) * PIXEL_AREA_KM2, 4) for c in range(n_tm_classes)]
        for r in range(n_tm_classes)
    ]
    matrix_pct = [
        [
            round((int(mat_counts[r, c]) / max(1, int(np.sum(mat_counts)))) * 100.0, 2)
            for c in range(n_tm_classes)
        ]
        for r in range(n_tm_classes)
    ]
    matrix_rows = []
    for r in range(n_tm_classes):
        for c in range(n_tm_classes):
            km2_cell = matrix_km2[r][c]
            if km2_cell <= 0.0:
                continue
            fk, fl, fc = tm_meta[r]
            tk, tl, tc = tm_meta[c]
            matrix_rows.append(
                {
                    "from_key": fk,
                    "from_label": fl,
                    "from_color": fc,
                    "to_key": tk,
                    "to_label": tl,
                    "to_color": tc,
                    "area_km2": km2_cell,
                    "percent_of_valid": matrix_pct[r][c],
                    "is_persistent": r == c,
                }
            )
    matrix_rows.sort(key=lambda item: (item["is_persistent"], -item["area_km2"]))
    transition_matrix = {
        "keys": [m[0] for m in tm_meta],
        "labels": [m[1] for m in tm_meta],
        "colors": [m[2] for m in tm_meta],
        "valid_area_km2": valid_km2_total,
        "matrix_km2": matrix_km2,
        "matrix_pct": matrix_pct,
        "rows": matrix_rows,
    }

    def _pct_change(new_val: float, old_val: float) -> float:
        return round(((new_val - old_val) / old_val) * 100.0, 2) if old_val > 0 else 0.0

    ex_break = suitability_res["excluded_breakdown_km2"]
    restricted_preserved_km2 = round(
        ex_break.get("water_and_buffer", 0.0)
        + ex_break.get("protected_areas", 0.0)
        + ex_break.get("steep_terrain", 0.0),
        4,
    )

    data_sources = [
        f"{baseline_source} (Observed baseline: {actual_baseline_year})",
        "OpenStreetMap Overpass API (clipped roads, water features, protected areas & buildings)",
    ]
    if suitability_res["dem_used"]:
        data_sources.append("Copernicus DEM GLO-30 (30 m elevation & terrain slope)")

    limitations = list(baseline_quality.get("limitations") or [])
    limitations.extend([
        f"Anchored to validated {actual_baseline_year} observations ({baseline_source}); observation dates: {', '.join(baseline_quality.get('observation_dates', []))}.",
        "Growth allocation uses weighted GIS suitability, ecosystem protection rules, and configurable assumptions—not guaranteed forecasts.",
        "Does not include municipal parcel zoning or private ownership.",
    ])
    if is_simulated and int(np.count_nonzero(effective_urban_base)) < 10 and int(((ds_res.get("datasets", {}).get("roads") or {}).get("metadata") or {}).get("feature_count", 0)) == 0:
        limitations.insert(
            0,
            "No existing built-up fabric (<0.001 km²) or mapped road network exists inside this polygon; scenario preserves natural ecosystems instead of fabricating unsupported residential construction.",
        )
    if not baseline_quality.get("is_2026_validated", False) and baseline_quality.get("fallback_reason"):
        limitations.insert(
            0,
            f"2026 Baseline Fallback Notice: {baseline_quality['fallback_reason']} The actual observation year displayed is {actual_baseline_year} (not labeled 2026).",
        )

    landuse_summary_obj = {
        "total_polygon_area_km2": predicted_summary["total_area_km2"],
        "valid_classified_area_km2": predicted_summary["valid_classified_km2"],
        "unclassified": predicted_summary["unclassified"],
        "baseline": baseline_summary["categories"],
        "baseline_2021": baseline_summary["categories"],
        "predicted": predicted_summary["categories"],
        "baseline_by_key": baseline_summary["by_key"],
        "predicted_by_key": predicted_summary["by_key"],
    }

    symbols_sample = generate_landuse_symbols(
        aoi=aoi,
        zoom=14,
        year=year,
        profile_key=profile_key,
        active_view_mode="future" if is_simulated else "baseline",
        db_path=db_path,
    )
    validation_res = validate_prediction_integrity(
        aoi=aoi,
        baseline_grid=baseline_grid,
        sim_grid=sim_grid,
        inside_poly=inside_poly,
        utm_transform=utm_transform,
        baseline_year=actual_baseline_year,
        target_year=year,
        is_simulated=is_simulated,
        baseline_quality=baseline_quality,
        landuse_summary=landuse_summary_obj,
        symbols_payload=symbols_sample,
    )

    payload_out = {
        "prediction_id": prediction_id,
        "aoi": aoi,
        "year": year,
        "baseline_year": actual_baseline_year,
        "baseline_source": baseline_source,
        "baseline_quality": baseline_quality,
        "horizon_years": horizon_years,
        "year_classification": year_classification,
        "year_label": year_label,
        "is_simulated": is_simulated,
        "overlay": overlay_info,
        "baseline_overlay": landuse_res["overlay"],
        "suitability_overlay": suitability_res["overlay"],
        "datasets": ds_res["datasets"],
        "warnings": ds_res["warnings"] + validation_res["warnings"],
        "landuse_summary": landuse_summary_obj,
        "urban_expansion": {
            "existing_built_up_km2": base_built_km2,
            "future_built_up_km2": pred_built_km2,
            "newly_developed_km2": newly_developed_km2,
            "percentage_increase": pct_increase,
            "future_urban_share_pct": predicted_summary["by_key"]["built_up"]["percent"],
            "capped_by_land_supply": capped,
        },
        "landuse_changes": {
            "agriculture_to_built_up_km2": agri_to_built,
            "vegetation_to_built_up_km2": veg_to_built,
            "other_to_built_up_km2": other_to_built,
            "transitions": transitions,
            "transition_matrix": transition_matrix,
        },
        "environmental_impact": {
            "forest_baseline_km2": baseline_summary["by_key"]["forest"]["area_km2"],
            "forest_predicted_km2": predicted_summary["by_key"]["forest"]["area_km2"],
            "forest_change_km2": round(
                predicted_summary["by_key"]["forest"]["area_km2"]
                - baseline_summary["by_key"]["forest"]["area_km2"],
                4,
            ),
            "forest_change_pct": _pct_change(
                predicted_summary["by_key"]["forest"]["area_km2"],
                baseline_summary["by_key"]["forest"]["area_km2"],
            ),
            "vegetation_baseline_km2": base_veg_km2,
            "vegetation_predicted_km2": pred_veg_km2,
            "vegetation_change_km2": round(pred_veg_km2 - base_veg_km2, 4),
            "vegetation_change_pct": _pct_change(pred_veg_km2, base_veg_km2),
            "agriculture_baseline_km2": base_agri_km2,
            "agriculture_predicted_km2": pred_agri_km2,
            "agriculture_change_km2": round(pred_agri_km2 - base_agri_km2, 4),
            "agriculture_change_pct": _pct_change(pred_agri_km2, base_agri_km2),
            "water_area_km2": pred_water_km2,
            "water_baseline_km2": base_water_km2,
            "water_change_km2": round(pred_water_km2 - base_water_km2, 4),
            "water_change_pct": _pct_change(pred_water_km2, base_water_km2),
            "restricted_areas_preserved_km2": restricted_preserved_km2,
            "water_and_buffer_km2": ex_break.get("water_and_buffer", 0.0),
            "steep_terrain_km2": ex_break.get("steep_terrain", 0.0),
            "protected_areas_km2": ex_break.get("protected_areas", 0.0),
        },
        "suitability": suitability_res,
        "prediction_details": {
            "selected_location": aoi["name"],
            "polygon_area_km2": aoi["area_km2"],
            "rasterized_area_km2": predicted_summary["total_area_km2"],
            "utm_epsg": aoi["utm_epsg"],
            "utm_zone_label": aoi["utm_zone_label"],
            "selected_year": year,
            "baseline_year": actual_baseline_year,
            "baseline_source": baseline_source,
            "baseline_quality": baseline_quality,
            "forecast_horizon_years": horizon_years,
            "year_classification": year_classification,
            "data_sources": data_sources,
            "assumptions": {
                "growth_profile": profile_label,
                "assumed_annual_growth_rate_pct": used_rate,
                "cumulative_expansion_target_pct": cumulative_target_pct,
                "neighborhood_contagion_weight": neighborhood_weight,
                "suitability_weights": suitability_res["normalized_weights"],
                "water_buffer_m": (weights_cfg or {}).get("water_buffer_m", 50.0),
                "max_slope_deg": (weights_cfg or {}).get("max_slope_deg", 25.0),
            },
            "limitations": limitations,
            "disclaimer": SIMULATION_DISCLAIMER,
        },
        "validation_checks": validation_res,
    }

    save_future_simulation(
        sim_id=prediction_id,
        aoi_id=aoi_id,
        years=[year],
        assumptions=payload_out["prediction_details"]["assumptions"],
        weights=suitability_res["normalized_weights"],
        results=payload_out,
        db_path=db_path,
    )
    return payload_out


def resolve_aoi_for_prediction(
    name: str,
    polygon_geojson: dict[str, Any] | None,
    aoi_id: str | None,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    """Resolve confirmed polygon GeoJSON or existing AOI ID cleanly (never substitutes default city)."""
    if polygon_geojson is not None:
        aoi = create_polygon_aoi(name=name, polygon_geojson=polygon_geojson)
        upsert_aoi(aoi, db_path=db_path)
        return aoi
    if aoi_id:
        from db import get_aoi

        found = get_aoi(aoi_id, db_path=db_path)
        if found is None:
            raise ValueError(f"Study area '{aoi_id}' was not found. Confirm an area first.")
        return found
    raise ValueError("Please draw and confirm a polygon before running prediction.")
