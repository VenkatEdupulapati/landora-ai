"""Cumulative year-wise (2030, 2040, 2050) urban growth simulation service."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from rasterio.warp import Resampling

from db import DATA_DIR, DB_PATH, get_dataset, save_future_simulation
from services.landuse_service import PIXEL_AREA_KM2, WORLDCOVER_CLASSES
from services.overlay_utils import export_utm_array_as_leaflet_png
from services.simulation_service import _allocate_scenario_pixels
from services.suitability_service import WATER_PROTECTED_CODES, compute_suitability

DEFAULT_BASELINE_YEAR = 2026
SUPPORTED_FUTURE_YEARS = (2030, 2040, 2050)
SUPPORTED_SCENARIOS = ("low", "medium", "high")

FUTURE_DISCLAIMER = (
    "These outputs are scenario-based spatial suitability projections driven by "
    "user-configurable growth rate assumptions, validated land cover baseline data, "
    "OpenStreetMap road/water constraints, and Copernicus DEM slope. They are "
    "exploratory planning tools—not guaranteed predictions."
)

# Color mapping for cumulative simulated future land-use maps.
# Codes 51/52/53 represent cumulative urban expansion rings added by 2030/2040/2050.
FUTURE_EXPANSION_COLORS: dict[int, tuple[int, int, int, int]] = {
    50: (185, 28, 28, 215),   # 2021 Baseline Built-up (crimson)
    51: (234, 88, 12, 225),   # 2021-2030 Expansion (deep orange)
    52: (245, 158, 11, 225),  # 2030-2040 Expansion (amber)
    53: (250, 204, 21, 230),  # 2040-2050 Expansion (gold)
}

YEAR_RING_CODE: dict[int, int] = {
    2030: 51,
    2040: 52,
    2050: 53,
}


def validate_future_years(years: list[int]) -> list[int]:
    """Validate and sort requested target years from supported horizons."""
    if not years:
        raise ValueError("Select at least one future year (2030, 2040, or 2050).")
    cleaned = sorted({int(y) for y in years})
    invalid = [y for y in cleaned if y not in SUPPORTED_FUTURE_YEARS]
    if invalid:
        raise ValueError(
            f"Unsupported future year(s): {invalid}. Supported years are 2030, 2040, and 2050."
        )
    return cleaned


def validate_scenarios(scenarios: list[str]) -> list[str]:
    """Validate requested growth scenario keys while preserving canonical order."""
    if not scenarios:
        raise ValueError("Select at least one growth scenario (low, medium, or high).")
    lowered = {s.strip().lower() for s in scenarios}
    invalid = [s for s in lowered if s not in SUPPORTED_SCENARIOS]
    if invalid:
        raise ValueError(
            f"Unsupported scenario(s): {invalid}. Supported scenarios are low, medium, and high."
        )
    return [s for s in SUPPORTED_SCENARIOS if s in lowered]


def _future_landuse_rgba(arr: np.ndarray) -> np.ndarray:
    """Colorize full simulated future land-use grid (WorldCover + cumulative urban rings)."""
    rgba = np.zeros((arr.shape[0], arr.shape[1], 4), dtype=np.uint8)
    for code, meta in WORLDCOVER_CLASSES.items():
        if code == 50:
            continue
        mask = arr == code
        if np.any(mask):
            rgba[mask] = meta["rgba"]
    for urban_code, color in FUTURE_EXPANSION_COLORS.items():
        mask = arr == urban_code
        if np.any(mask):
            rgba[mask] = color
    return rgba


def _summarize_landuse_snapshot(
    grid: np.ndarray,
    baseline_stats: dict[str, Any] | None = None,
    inside_poly: np.ndarray | None = None,
) -> dict[str, Any]:
    """Compute Built-up, Agriculture, Vegetation, Grassland, Bare, and Water stats + % changes."""
    vals = grid[inside_poly] if inside_poly is not None else grid
    total_px = int(vals.size)
    total_area_km2 = round(total_px * PIXEL_AREA_KM2, 4)

    built_px = int(np.count_nonzero(np.isin(vals, (50, 51, 52, 53))))
    agri_px = int(np.count_nonzero(vals == 40))
    tree_px = int(np.count_nonzero(vals == 10))
    shrub_px = int(np.count_nonzero(vals == 20))
    mangrove_px = int(np.count_nonzero(vals == 95))
    grass_px = int(np.count_nonzero(vals == 30))
    bare_px = int(np.count_nonzero(vals == 60))
    water_px = int(np.count_nonzero(np.isin(vals, (80, 90))))

    veg_all_px = tree_px + shrub_px + mangrove_px + grass_px

    built_km2 = round(built_px * PIXEL_AREA_KM2, 4)
    agri_km2 = round(agri_px * PIXEL_AREA_KM2, 4)
    veg_km2 = round(veg_all_px * PIXEL_AREA_KM2, 4)
    tree_km2 = round(tree_px * PIXEL_AREA_KM2, 4)
    grass_km2 = round(grass_px * PIXEL_AREA_KM2, 4)
    bare_km2 = round(bare_px * PIXEL_AREA_KM2, 4)
    water_km2 = round(water_px * PIXEL_AREA_KM2, 4)

    stats: dict[str, Any] = {
        "total_area_km2": total_area_km2,
        "built_up_km2": built_km2,
        "built_up_share_pct": round((built_km2 / total_area_km2) * 100.0, 2),
        "agriculture_km2": agri_km2,
        "agriculture_share_pct": round((agri_km2 / total_area_km2) * 100.0, 2),
        "vegetation_km2": veg_km2,
        "vegetation_share_pct": round((veg_km2 / total_area_km2) * 100.0, 2),
        "tree_cover_km2": tree_km2,
        "grassland_km2": grass_km2,
        "bare_open_km2": bare_km2,
        "water_km2": water_km2,
        "water_share_pct": round((water_km2 / total_area_km2) * 100.0, 2),
    }

    if baseline_stats is not None:
        def _pct_delta(cur: float, base: float) -> float:
            if base <= 0.0:
                return 0.0
            return round(((cur - base) / base) * 100.0, 2)

        new_built = round(built_km2 - baseline_stats["built_up_km2"], 4)
        agri_delta = round(agri_km2 - baseline_stats["agriculture_km2"], 4)
        veg_delta = round(veg_km2 - baseline_stats["vegetation_km2"], 4)
        water_delta = round(water_km2 - baseline_stats["water_km2"], 4)

        stats.update(
            {
                "new_built_up_vs_2021_km2": new_built,
                "built_up_change_pct": _pct_delta(built_km2, baseline_stats["built_up_km2"]),
                "agriculture_change_km2": agri_delta,
                "agriculture_change_pct": _pct_delta(agri_km2, baseline_stats["agriculture_km2"]),
                "vegetation_change_km2": veg_delta,
                "vegetation_change_pct": _pct_delta(veg_km2, baseline_stats["vegetation_km2"]),
                "water_change_km2": water_delta,
                "water_change_pct": _pct_delta(water_km2, baseline_stats["water_km2"]),
            }
        )
    else:
        stats.update(
            {
                "new_built_up_vs_2021_km2": 0.0,
                "built_up_change_pct": 0.0,
                "agriculture_change_km2": 0.0,
                "agriculture_change_pct": 0.0,
                "vegetation_change_km2": 0.0,
                "vegetation_change_pct": 0.0,
                "water_change_km2": 0.0,
                "water_change_pct": 0.0,
            }
        )
    return stats


def _compound_expansion_fraction(
    annual_rate_pct: float, target_year: int, baseline_year: int = DEFAULT_BASELINE_YEAR
) -> float:
    """Compute cumulative expansion fraction over actual baseline year from assumed annual rate."""
    elapsed_years = max(0, target_year - baseline_year)
    return ((1.0 + (annual_rate_pct / 100.0)) ** elapsed_years) - 1.0


def run_future_urban_simulation(
    aoi: dict[str, Any],
    years: list[int] | None = None,
    scenarios: list[str] | None = None,
    weights_cfg: dict[str, Any] | None = None,
    assumptions_cfg: dict[str, Any] | None = None,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    """Run cumulative year-wise (2030/2040/2050) urban growth simulation across scenarios."""
    aoi_id = aoi["aoi_id"]
    selected_years = validate_future_years(years or list(SUPPORTED_FUTURE_YEARS))
    selected_scenarios = validate_scenarios(scenarios or list(SUPPORTED_SCENARIOS))

    assumptions = {
        "low_annual_rate_pct": 1.0,
        "medium_annual_rate_pct": 2.2,
        "high_annual_rate_pct": 4.0,
        "neighborhood_weight": 0.22,
        **(assumptions_cfg or {}),
    }

    # Step 1: Reuse existing weighted GIS suitability + exclusion engine.
    lc_rec = get_dataset(aoi_id, "landcover", db_path=db_path) or {}
    lc_meta = lc_rec.get("metadata") or {}
    actual_baseline_year = int(lc_meta.get("baseline_year") or 2021)
    baseline_source = lc_meta.get("baseline_source") or f"Observed Land Cover ({actual_baseline_year})"

    suitability_result = compute_suitability(aoi, weights_cfg=weights_cfg, db_path=db_path)

    lc_utm_path = DATA_DIR / "outputs" / f"{aoi_id}_landcover_utm.tif"
    suit_tif = DATA_DIR / "outputs" / f"{aoi_id}_suitability_utm.tif"
    dev_tif = DATA_DIR / "outputs" / f"{aoi_id}_developable_utm.tif"
    urban_tif = DATA_DIR / "outputs" / f"{aoi_id}_existing_urban_utm.tif"

    with rasterio.open(lc_utm_path) as lc_src:
        lc_utm = lc_src.read(1)
        utm_transform = lc_src.transform
        dst_crs = lc_src.crs
    with rasterio.open(suit_tif) as s_src:
        suit_raw = s_src.read(1)
        suitability = np.where(suit_raw >= 0.0, suit_raw, 0.0).astype(np.float32)
    with rasterio.open(dev_tif) as d_src:
        developable_mask = d_src.read(1) == 1
    with rasterio.open(urban_tif) as u_src:
        existing_urban_mask = u_src.read(1) == 1

    poly_mask_path = DATA_DIR / "outputs" / f"{aoi_id}_poly_mask_utm.tif"
    if poly_mask_path.is_file():
        with rasterio.open(poly_mask_path) as p_src:
            inside_poly = p_src.read(1) == 1
    else:
        inside_poly = np.ones_like(lc_utm, dtype=bool)

    developable_mask &= inside_poly
    existing_urban_mask &= inside_poly

    # Harmonize 2021 baseline grid cleanly: incorporate non-water OSM buildings as existing built-up
    # so 2021 + cumulative new expansion equals exact total built-up in every future year.
    water_protected = np.isin(lc_utm, WATER_PROTECTED_CODES) | (lc_utm == 0)
    effective_urban_2021 = existing_urban_mask & ~water_protected
    baseline_grid_2021 = np.where(effective_urban_2021, 50, lc_utm)
    baseline_grid_2021 = np.where(inside_poly, baseline_grid_2021, 0).astype(np.uint8)
    baseline_stats = _summarize_landuse_snapshot(
        baseline_grid_2021, baseline_stats=None, inside_poly=inside_poly
    )

    existing_px = int(np.count_nonzero(effective_urban_2021))
    developable_px = int(np.count_nonzero(developable_mask))
    anchor_px = existing_px if existing_px >= 50 else max(100, int(developable_px * 0.15))

    scenario_meta = {
        "low": ("Low Growth", float(assumptions["low_annual_rate_pct"])),
        "medium": ("Medium Growth", float(assumptions["medium_annual_rate_pct"])),
        "high": ("High Growth", float(assumptions["high_annual_rate_pct"])),
    }
    nbr_weight = float(assumptions.get("neighborhood_weight", 0.22))

    scenarios_out: dict[str, Any] = {}
    year_comparison: list[dict[str, Any]] = []
    scenario_comparison: list[dict[str, Any]] = []

    for sc_key in selected_scenarios:
        sc_label, annual_rate = scenario_meta[sc_key]
        current_urban = effective_urban_2021.copy()
        remaining_developable = developable_mask.copy()
        sim_lc_grid = baseline_grid_2021.copy()
        cumulative_added_px = 0

        years_data: dict[str, Any] = {}

        # Step sequentially through the canonical horizons up to max(selected_years)
        # so 2040 always builds cumulatively on 2030 and 2050 builds cumulatively on 2040.
        max_year = max(selected_years)
        for yr in SUPPORTED_FUTURE_YEARS:
            if yr > max_year:
                break

            cum_fraction = _compound_expansion_fraction(annual_rate, yr, actual_baseline_year)
            desired_cum_px = min(developable_px, max(1, int(round(anchor_px * cum_fraction))))
            delta_px = max(0, desired_cum_px - cumulative_added_px)

            newly_added = _allocate_scenario_pixels(
                suitability=suitability,
                developable_mask=remaining_developable,
                existing_urban_mask=current_urban,
                target_new_pixels=delta_px,
                neighborhood_weight=nbr_weight,
                steps=4,
            )

            ring_code = YEAR_RING_CODE[yr]
            sim_lc_grid[newly_added] = ring_code
            current_urban |= newly_added
            remaining_developable &= ~newly_added
            cumulative_added_px += int(np.count_nonzero(newly_added))

            if yr in selected_years:
                out_tif = DATA_DIR / "outputs" / f"{aoi_id}_future_{sc_key}_{yr}_utm.tif"
                with rasterio.open(
                    out_tif,
                    "w",
                    driver="GTiff",
                    height=sim_lc_grid.shape[0],
                    width=sim_lc_grid.shape[1],
                    count=1,
                    dtype="uint8",
                    crs=dst_crs,
                    transform=utm_transform,
                    compress="LZW",
                    nodata=0,
                ) as dst:
                    dst.write(sim_lc_grid, 1)

                overlay_meta = export_utm_array_as_leaflet_png(
                    sim_lc_grid,
                    utm_transform,
                    aoi["utm_epsg"],
                    _future_landuse_rgba,
                    DATA_DIR / "outputs" / f"{aoi_id}_future_{sc_key}_{yr}.png",
                    resampling=Resampling.nearest,
                    src_nodata=0,
                )

                stats = _summarize_landuse_snapshot(
                    sim_lc_grid, baseline_stats=baseline_stats, inside_poly=inside_poly
                )
                yr_entry = {
                    "year": yr,
                    "scenario_key": sc_key,
                    "scenario_label": sc_label,
                    "assumed_annual_rate_pct": annual_rate,
                    "assumed_cumulative_target_pct": round(cum_fraction * 100.0, 2),
                    "incremental_added_km2": round(int(np.count_nonzero(newly_added)) * PIXEL_AREA_KM2, 4),
                    "capped_by_land_supply": desired_cum_px >= developable_px,
                    "stats": stats,
                    "overlay": {
                        "url": f"/api/aoi/{aoi_id}/overlays/{overlay_meta['filename']}",
                        "bounds": overlay_meta["leaflet_bounds"],
                    },
                }
                years_data[str(yr)] = yr_entry

                year_comparison.append(
                    {
                        "scenario_key": sc_key,
                        "scenario": sc_label,
                        "year": yr,
                        **stats,
                    }
                )

        final_year = str(selected_years[-1])
        final_stats = years_data[final_year]["stats"]
        scenarios_out[sc_key] = {
            "key": sc_key,
            "label": sc_label,
            "assumed_annual_rate_pct": annual_rate,
            "years": years_data,
        }
        scenario_comparison.append(
            {
                "scenario_key": sc_key,
                "scenario": sc_label,
                "assumed_annual_rate_pct": annual_rate,
                "final_year": int(final_year),
                **final_stats,
            }
        )

    methodology_notes = [
        f"Baseline Year: {baseline_source} ({actual_baseline_year}) harmonized with OSM building footprints on a {aoi['area_km2']} km² local UTM grid (EPSG:{aoi['utm_epsg']}).",
        "Suitability Model: Weighted GIS multi-criteria scoring combining Euclidean distance to OSM roads, distance to existing built-up areas, land-cover developability, and Copernicus DEM slope.",
        "Hard Protections: Water bodies, herbaceous wetlands, mangroves, snow/ice, OSM water features + safety buffer, and steep slopes are strictly masked out from urban allocation.",
        f"Cumulative Horizon Allocation: Expansion for 2030, 2040, and 2050 is computed cumulatively from the actual {actual_baseline_year} baseline year.",
        "Transparency Note: Growth rates are user-configurable scenario assumptions—not guaranteed forecasts.",
    ]

    sim_id = f"fsim_{uuid.uuid4().hex[:10]}"
    payload_out = {
        "sim_id": sim_id,
        "aoi_id": aoi_id,
        "baseline_year": actual_baseline_year,
        "baseline_source": baseline_source,
        "selected_years": selected_years,
        "selected_scenarios": selected_scenarios,
        "assumptions": assumptions,
        "suitability": suitability_result,
        "baseline_stats": baseline_stats,
        "scenarios": scenarios_out,
        "year_comparison": year_comparison,
        "scenario_comparison": scenario_comparison,
        "methodology_notes": methodology_notes,
        "disclaimer": FUTURE_DISCLAIMER,
    }

    save_future_simulation(
        sim_id=sim_id,
        aoi_id=aoi_id,
        years=selected_years,
        assumptions=assumptions,
        weights=suitability_result["normalized_weights"],
        results=payload_out,
        db_path=db_path,
    )
    return payload_out
