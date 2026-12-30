"""Scenario-based urban growth simulation (Low/Medium/High) and environmental impact."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from rasterio.warp import Resampling
from scipy.ndimage import uniform_filter

from db import DATA_DIR, DB_PATH, save_simulation_run
from services.landuse_service import PIXEL_AREA_KM2, WORLDCOVER_CLASSES
from services.overlay_utils import export_utm_array_as_leaflet_png
from services.suitability_service import compute_suitability

SIMULATION_DISCLAIMER = (
    "Simulated urban growth layers represent scenario-based GIS suitability allocations "
    "(driven by road access, existing urban adjacency, land cover, slope, and water exclusions). "
    "They are exploratory planning indicators, not guaranteed predictions of future development."
)


def _sim_rgba(arr: np.ndarray) -> np.ndarray:
    """Colorize simulation grid: 1 = Existing Urban (dark crimson), 2 = New Growth (amber-orange)."""
    rgba = np.zeros((arr.shape[0], arr.shape[1], 4), dtype=np.uint8)
    existing = arr == 1
    new_growth = arr == 2
    rgba[existing] = (155, 34, 38, 175)
    rgba[new_growth] = (255, 145, 0, 225)
    return rgba


def _allocate_scenario_pixels(
    suitability: np.ndarray,
    developable_mask: np.ndarray,
    existing_urban_mask: np.ndarray,
    target_new_pixels: int,
    neighborhood_weight: float = 0.22,
    steps: int = 5,
) -> np.ndarray:
    """Allocate new urban pixels iteratively using suitability + 5x5 neighborhood contagion."""
    if target_new_pixels <= 0 or not np.any(developable_mask):
        return np.zeros_like(developable_mask, dtype=bool)

    available = developable_mask.copy()
    max_possible = int(np.count_nonzero(available))
    remaining = min(target_new_pixels, max_possible)

    current_urban = existing_urban_mask.copy()
    new_urban = np.zeros_like(developable_mask, dtype=bool)
    base_weight = 1.0 - neighborhood_weight

    for step_idx in range(steps):
        if remaining <= 0:
            break
        steps_left = steps - step_idx
        quota = remaining if steps_left == 1 else max(1, remaining // steps_left)

        # Focal 5x5 neighborhood density rewards contiguous expansion along urban fringes.
        nbr_density = uniform_filter(current_urban.astype(np.float32), size=5, mode="nearest")
        score_grid = (base_weight * suitability) + (neighborhood_weight * nbr_density)

        cand_indices = np.flatnonzero(available)
        if cand_indices.size == 0:
            break

        cand_scores = score_grid.ravel()[cand_indices]
        take = min(quota, cand_indices.size)
        if take >= cand_indices.size:
            chosen_flat = cand_indices
        else:
            top_pos = np.argpartition(cand_scores, -take)[-take:]
            chosen_flat = cand_indices[top_pos]

        new_urban.ravel()[chosen_flat] = True
        current_urban.ravel()[chosen_flat] = True
        available.ravel()[chosen_flat] = False
        remaining -= chosen_flat.size

    return new_urban


def _compute_conversion_and_impact(
    lc_utm: np.ndarray,
    existing_urban_mask: np.ndarray,
    new_urban_mask: np.ndarray,
    suitability: np.ndarray,
    total_area_km2: float,
) -> dict[str, Any]:
    """Compute land conversion matrix and environmental impact indicators for one scenario."""
    existing_km2 = round(int(np.count_nonzero(existing_urban_mask)) * PIXEL_AREA_KM2, 4)
    new_km2 = round(int(np.count_nonzero(new_urban_mask)) * PIXEL_AREA_KM2, 4)
    future_km2 = round(existing_km2 + new_km2, 4)

    # Baseline agricultural & green land totals (for % loss calculations).
    base_crop_km2 = round(int(np.count_nonzero(lc_utm == 40)) * PIXEL_AREA_KM2, 4)
    base_tree_km2 = round(int(np.count_nonzero(lc_utm == 10)) * PIXEL_AREA_KM2, 4)
    base_veg_all_km2 = round(
        int(np.count_nonzero(np.isin(lc_utm, (10, 20, 30)))) * PIXEL_AREA_KM2, 4
    )

    converted_codes, converted_counts = np.unique(lc_utm[new_urban_mask], return_counts=True)
    loss_by_code = {
        int(c): round(int(cnt) * PIXEL_AREA_KM2, 4)
        for c, cnt in zip(converted_codes, converted_counts)
    }

    cropland_lost = loss_by_code.get(40, 0.0)
    tree_lost = loss_by_code.get(10, 0.0)
    shrub_lost = loss_by_code.get(20, 0.0)
    grass_lost = loss_by_code.get(30, 0.0)
    bare_converted = loss_by_code.get(60, 0.0)
    veg_lost_total = round(tree_lost + shrub_lost + grass_lost, 4)

    conversion_breakdown = [
        {
            "code": code,
            "name": WORLDCOVER_CLASSES.get(code, {"name": f"Class {code}"})["name"],
            "color": WORLDCOVER_CLASSES.get(code, {"color": "#808080"})["color"],
            "lost_km2": km2,
            "share_of_new_growth_pct": round((km2 / new_km2) * 100.0, 2) if new_km2 > 0 else 0.0,
        }
        for code, km2 in sorted(loss_by_code.items(), key=lambda kv: kv[1], reverse=True)
    ]

    agri_loss_pct = round((cropland_lost / base_crop_km2) * 100.0, 2) if base_crop_km2 > 0 else 0.0
    green_loss_pct = round((veg_lost_total / base_veg_all_km2) * 100.0, 2) if base_veg_all_km2 > 0 else 0.0

    # Simple transparent pressure rating based on share of remaining cropland + forest consumed.
    sensitive_loss_ratio = (
        (cropland_lost + tree_lost) / max(0.01, base_crop_km2 + base_tree_km2)
    )
    if sensitive_loss_ratio < 0.08:
        pressure = "Low"
    elif sensitive_loss_ratio < 0.20:
        pressure = "Moderate"
    elif sensitive_loss_ratio < 0.35:
        pressure = "Elevated"
    else:
        pressure = "High"

    mean_sel_suit = (
        round(float(np.mean(suitability[new_urban_mask])), 4)
        if np.any(new_urban_mask)
        else 0.0
    )

    return {
        "existing_urban_km2": existing_km2,
        "new_urban_km2": new_km2,
        "future_total_urban_km2": future_km2,
        "future_urban_share_pct": round((future_km2 / total_area_km2) * 100.0, 2),
        "urban_expansion_over_existing_pct": round((new_km2 / existing_km2) * 100.0, 2)
        if existing_km2 > 0
        else 0.0,
        "mean_selected_suitability": mean_sel_suit,
        "impacts": {
            "cropland_lost_km2": cropland_lost,
            "cropland_loss_pct": agri_loss_pct,
            "tree_cover_lost_km2": tree_lost,
            "shrubland_lost_km2": shrub_lost,
            "grassland_lost_km2": grass_lost,
            "bare_sparse_converted_km2": bare_converted,
            "total_vegetation_lost_km2": veg_lost_total,
            "vegetation_loss_pct": green_loss_pct,
            "remaining_cropland_km2": round(max(0.0, base_crop_km2 - cropland_lost), 4),
            "remaining_vegetation_km2": round(max(0.0, base_veg_all_km2 - veg_lost_total), 4),
            "environmental_pressure": pressure,
        },
        "conversion_breakdown": conversion_breakdown,
    }


def run_growth_simulation(
    aoi: dict[str, Any],
    weights_cfg: dict[str, Any] | None = None,
    low_growth_pct: float = 10.0,
    medium_growth_pct: float = 25.0,
    high_growth_pct: float = 50.0,
    neighborhood_weight: float = 0.22,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    """Compute suitability and run Low, Medium, and High urban growth scenarios."""
    aoi_id = aoi["aoi_id"]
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

    existing_px = int(np.count_nonzero(existing_urban_mask))
    developable_px = int(np.count_nonzero(developable_mask))
    total_area_km2 = suitability_result["total_area_km2"]

    # Fallback anchor if an undeveloped/rural AOI has almost no existing urban pixels.
    anchor_px = existing_px if existing_px >= 50 else max(100, int(developable_px * 0.15))

    scenario_defs = (
        ("low", "Low Growth", low_growth_pct),
        ("medium", "Medium Growth", medium_growth_pct),
        ("high", "High Growth", high_growth_pct),
    )

    scenarios_out: dict[str, Any] = {}
    comparison: list[dict[str, Any]] = []

    for key, label, growth_pct in scenario_defs:
        target_px = min(developable_px, max(1, int(round(anchor_px * (growth_pct / 100.0)))))
        new_urban_mask = _allocate_scenario_pixels(
            suitability=suitability,
            developable_mask=developable_mask,
            existing_urban_mask=existing_urban_mask,
            target_new_pixels=target_px,
            neighborhood_weight=neighborhood_weight,
        )

        # Export scenario categorical GeoTIFF (0=other, 1=existing urban, 2=new growth).
        sim_grid = np.zeros_like(lc_utm, dtype=np.uint8)
        sim_grid[existing_urban_mask] = 1
        sim_grid[new_urban_mask] = 2

        sim_tif = DATA_DIR / "outputs" / f"{aoi_id}_sim_{key}_utm.tif"
        with rasterio.open(
            sim_tif,
            "w",
            driver="GTiff",
            height=sim_grid.shape[0],
            width=sim_grid.shape[1],
            count=1,
            dtype="uint8",
            crs=dst_crs,
            transform=utm_transform,
            compress="LZW",
            nodata=0,
        ) as dst:
            dst.write(sim_grid, 1)

        overlay_meta = export_utm_array_as_leaflet_png(
            sim_grid,
            utm_transform,
            aoi["utm_epsg"],
            _sim_rgba,
            DATA_DIR / "outputs" / f"{aoi_id}_sim_{key}.png",
            resampling=Resampling.nearest,
            src_nodata=0,
        )

        metrics = _compute_conversion_and_impact(
            lc_utm=lc_utm,
            existing_urban_mask=existing_urban_mask,
            new_urban_mask=new_urban_mask,
            suitability=suitability,
            total_area_km2=total_area_km2,
        )

        scenarios_out[key] = {
            "key": key,
            "label": label,
            "configured_growth_pct": growth_pct,
            "capped_by_land_supply": target_px >= developable_px,
            **metrics,
            "overlay": {
                "url": f"/api/aoi/{aoi_id}/overlays/{overlay_meta['filename']}",
                "bounds": overlay_meta["leaflet_bounds"],
            },
        }
        comparison.append(
            {
                "scenario": label,
                "key": key,
                "existing_urban_km2": metrics["existing_urban_km2"],
                "new_urban_km2": metrics["new_urban_km2"],
                "future_total_urban_km2": metrics["future_total_urban_km2"],
                "future_urban_share_pct": metrics["future_urban_share_pct"],
                "cropland_lost_km2": metrics["impacts"]["cropland_lost_km2"],
                "tree_cover_lost_km2": metrics["impacts"]["tree_cover_lost_km2"],
                "total_vegetation_lost_km2": metrics["impacts"]["total_vegetation_lost_km2"],
                "bare_sparse_converted_km2": metrics["impacts"]["bare_sparse_converted_km2"],
                "environmental_pressure": metrics["impacts"]["environmental_pressure"],
            }
        )

    run_id = f"run_{uuid.uuid4().hex[:10]}"
    save_simulation_run(
        run_id=run_id,
        aoi_id=aoi_id,
        weights=suitability_result["normalized_weights"],
        scenarios=scenarios_out,
        summary={"comparison": comparison, "suitability_summary": {
            "developable_area_km2": suitability_result["developable_area_km2"],
            "excluded_breakdown_km2": suitability_result["excluded_breakdown_km2"],
            "mean_suitability": suitability_result["mean_suitability"],
            "dem_used": suitability_result["dem_used"],
        }},
        db_path=db_path,
    )

    return {
        "run_id": run_id,
        "aoi_id": aoi_id,
        "suitability": suitability_result,
        "scenarios": scenarios_out,
        "comparison": comparison,
        "disclaimer": SIMULATION_DISCLAIMER,
    }
