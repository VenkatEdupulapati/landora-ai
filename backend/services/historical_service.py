"""Global 2016-2026 historical land-cover ingestion, harmonization, and transition analysis."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from rasterio.warp import Resampling, reproject

from db import DATA_DIR, DB_PATH, upsert_aoi
from services.data_fetcher import fetch_historical_glc_fcs30d, fetch_worldcover
from services.landuse_service import GRID_RESOLUTION_M, PIXEL_AREA_KM2, WORLDCOVER_CLASSES, compute_aoi_utm_grid
from services.overlay_utils import export_utm_array_as_leaflet_png
from services.sentinel_baseline_service import (
    _aoi_polygon_utm_mask,
    build_sentinel2_2026_composite,
    fetch_io_lulc,
)
from services.simulation_service import _allocate_scenario_pixels
from services.suitability_service import WATER_PROTECTED_CODES

GLC_TO_WC: dict[int, int] = {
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


def _hist_rgba(arr: np.ndarray) -> np.ndarray:
    rgba = np.zeros((arr.shape[0], arr.shape[1], 4), dtype=np.uint8)
    for code, meta in WORLDCOVER_CLASSES.items():
        mask = arr == code
        if np.any(mask):
            rgba[mask] = meta["rgba"]
    return rgba


def _compute_historical_backtest(
    grids_by_year: dict[int, np.ndarray],
    timeline: list[dict[str, Any]],
    inside_poly: np.ndarray,
    utm_transform: rasterio.Affine,
) -> dict[str, Any]:
    """Back-test GIS growth allocation between two independent 10m historical reference maps."""
    ten_m_years = [t["year"] for t in timeline if t.get("resolution_m") == 10.0 and t["year"] in grids_by_year]
    if len(ten_m_years) < 2:
        return {
            "available": False,
            "reason": "Requires at least two independent 10m observed historical epochs (e.g. 2021 ESA WorldCover and 2023 IO LULC or 2026 Sentinel-2) to compute spatial validation metrics.",
        }

    y0 = 2021 if 2021 in ten_m_years else ten_m_years[0]
    y1 = 2023 if (2023 in ten_m_years and y0 < 2023) else ten_m_years[-1]
    if y1 <= y0:
        return {"available": False, "reason": "Insufficient temporal separation between 10m observations."}

    g0 = grids_by_year[y0]
    g1 = grids_by_year[y1]
    valid = inside_poly & (g0 > 0) & (g1 > 0)
    n_valid = int(np.count_nonzero(valid))
    if n_valid < 20:
        return {"available": False, "reason": "Fewer than 20 overlapping valid pixels between t0 and t1."}

    val_labels = ["Built-up", "Forest", "Shrub / Grass", "Agriculture", "Water", "Bare"]
    lut_val = np.full(256, 5, dtype=np.uint8)
    lut_val[50] = 0
    lut_val[51] = 0
    lut_val[10] = 1
    lut_val[95] = 1
    lut_val[20] = 2
    lut_val[30] = 2
    lut_val[100] = 2
    lut_val[40] = 3
    lut_val[70] = 4
    lut_val[80] = 4
    lut_val[90] = 4
    lut_val[60] = 5

    base_urban = (g0 == 50) & valid
    water_prot = np.isin(g0, WATER_PROTECTED_CODES)
    dev_mask = valid & ~base_urban & ~water_prot

    from scipy.ndimage import distance_transform_edt

    if np.any(base_urban):
        dist_u = distance_transform_edt(~base_urban) * GRID_RESOLUTION_M
        suit_t0 = np.exp(-dist_u / 500.0).astype(np.float32)
    else:
        suit_t0 = np.full(g0.shape, 0.25, dtype=np.float32)
    lc_weights = np.where(g0 == 60, 0.90, np.where(np.isin(g0, (20, 30)), 0.50, np.where(g0 == 40, 0.30, 0.10)))
    suit_t0 = np.where(dev_mask, (0.65 * suit_t0) + (0.35 * lc_weights), 0.0).astype(np.float32)

    obs_b0 = int(np.count_nonzero(base_urban))
    obs_b1 = int(np.count_nonzero((g1 == 50) & valid))
    obs_delta_px = max(0, obs_b1 - obs_b0)

    if obs_delta_px > 0 and np.any(dev_mask):
        alloc_new = _allocate_scenario_pixels(
            suitability=suit_t0,
            developable_mask=dev_mask,
            existing_urban_mask=base_urban,
            target_new_pixels=obs_delta_px,
            neighborhood_weight=0.22,
            steps=3,
        )
    else:
        alloc_new = np.zeros_like(base_urban, dtype=bool)

    sim_t1 = np.where(alloc_new, 50, g0)
    y_pred = lut_val[sim_t1[valid]]
    y_true = lut_val[g1[valid]]

    overall_acc = round(float(np.mean(y_pred == y_true) * 100.0), 2)
    cm = np.zeros((6, 6), dtype=int)
    for t_cls, p_cls in zip(y_true, y_pred):
        cm[int(t_cls), int(p_cls)] += 1

    per_class: list[dict[str, Any]] = []
    ious: list[float] = []
    for idx, cname in enumerate(val_labels):
        tp = int(cm[idx, idx])
        fp = int(np.sum(cm[:, idx]) - tp)
        fn = int(np.sum(cm[idx, :]) - tp)
        support = int(np.sum(cm[idx, :]))
        if support == 0 and (tp + fp) == 0:
            continue
        prec = round((tp / (tp + fp)) * 100.0, 2) if (tp + fp) > 0 else 0.0
        rec = round((tp / (tp + fn)) * 100.0, 2) if (tp + fn) > 0 else 0.0
        denom_iou = tp + fp + fn
        iou = round((tp / denom_iou), 4) if denom_iou > 0 else 0.0
        f1 = round((2 * prec * rec) / (prec + rec), 2) if (prec + rec) > 0 else 0.0
        if idx == 0:
            ious.append(iou)
        per_class.append({
            "class": cname,
            "precision_pct": prec,
            "recall_pct": rec,
            "f1_pct": f1,
            "iou": iou,
            "support_pixels": support,
        })

    built_iou = ious[0] if ious else None
    obs_new_mask = (g1[valid] == 50) & (g0[valid] != 50)
    pred_new_mask = alloc_new[valid]
    if np.any(obs_new_mask) or np.any(pred_new_mask):
        inter_new = int(np.count_nonzero(obs_new_mask & pred_new_mask))
        union_new = int(np.count_nonzero(obs_new_mask | pred_new_mask))
        change_agree = round((inter_new / max(1, union_new)) * 100.0, 2)
    else:
        change_agree = None

    src0 = next((t["source"] for t in timeline if t["year"] == y0), str(y0))
    src1 = next((t["source"] for t in timeline if t["year"] == y1), str(y1))
    return {
        "available": True,
        "t0_year": y0,
        "t1_year": y1,
        "t0_source": src0,
        "t1_source": src1,
        "pixels_evaluated": n_valid,
        "overall_accuracy_pct": overall_acc,
        "built_up_iou": built_iou,
        "built_up_change_agreement_pct": change_agree,
        "observed_new_urban_km2": round(int(np.count_nonzero(obs_new_mask)) * PIXEL_AREA_KM2, 4),
        "simulated_new_urban_km2": round(int(np.count_nonzero(pred_new_mask)) * PIXEL_AREA_KM2, 4),
        "per_class_metrics": per_class,
        "confusion_matrix": {"labels": val_labels, "matrix": cm.tolist()},
        "note": (
            f"Back-test simulated {y0} -> {y1} over {n_valid} overlapping 10m pixels "
            "using suitability-constrained allocation. Class definitions differ across independent archives."
        ),
    }


def _summarize_wc_grid(grid: np.ndarray, inside_poly: np.ndarray) -> dict[str, Any]:
    vals = grid[inside_poly]
    total_px = int(vals.size)
    valid_px = int(np.count_nonzero(vals))
    total_km2 = round(total_px * PIXEL_AREA_KM2, 4)

    built_px = int(np.count_nonzero(vals == 50))
    agri_px = int(np.count_nonzero(vals == 40))
    forest_px = int(np.count_nonzero(np.isin(vals, (10, 95))))
    shrub_px = int(np.count_nonzero(vals == 20))
    grass_px = int(np.count_nonzero(np.isin(vals, (30, 100))))
    veg_px = forest_px + shrub_px + grass_px
    water_px = int(np.count_nonzero(np.isin(vals, (70, 80, 90))))
    other_px = max(0, valid_px - (built_px + agri_px + veg_px + water_px))

    def _km2(px: int) -> float:
        return round(px * PIXEL_AREA_KM2, 4)

    def _pct(px: int) -> float:
        return round((px / max(1, valid_px)) * 100.0, 2) if valid_px > 0 else 0.0

    return {
        "total_area_km2": total_km2,
        "valid_classified_km2": _km2(valid_px),
        "valid_coverage_pct": round((valid_px / max(1, total_px)) * 100.0, 2),
        "built_up_km2": _km2(built_px),
        "built_up_pct": _pct(built_px),
        "forest_km2": _km2(forest_px),
        "shrubland_km2": _km2(shrub_px),
        "grassland_km2": _km2(grass_px),
        "agriculture_km2": _km2(agri_px),
        "agriculture_pct": _pct(agri_px),
        "vegetation_km2": _km2(veg_px),
        "vegetation_pct": _pct(veg_px),
        "water_km2": _km2(water_px),
        "water_pct": _pct(water_px),
        "other_km2": _km2(other_px),
        "other_pct": _pct(other_px),
    }


def analyze_historical_timeline(
    aoi: dict[str, Any],
    db_path: Path = DB_PATH,
    precomputed_s2: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Retrieve and compare real historical observations (~2016 to 2026) strictly inside confirmed polygon."""
    upsert_aoi(aoi, db_path=db_path)
    aoi_id = aoi["aoi_id"]
    width, height, utm_transform = compute_aoi_utm_grid(aoi)
    dst_crs = f"EPSG:{aoi['utm_epsg']}"
    inside_poly = _aoi_polygon_utm_mask(aoi, width, height, utm_transform)

    # Candidate observation epochs between 2016 and 2026 using real public global archives
    epoch_specs = [
        (2016, "glc_fcs30d", "GLC_FCS30D 2016 (30 m)", 30.0, "2016-01-01 to 2016-12-31"),
        (2019, "glc_fcs30d", "GLC_FCS30D 2019 (30 m)", 30.0, "2019-01-01 to 2019-12-31"),
        (2021, "worldcover", "ESA WorldCover 2021 (10 m)", 10.0, "2021-01-01 to 2021-12-31"),
        (2023, "io_lulc", "Impact Observatory / Esri 10m LULC (2023)", 10.0, "2023-01-01 to 2023-12-31"),
        (2026, "s2_2026", "Sentinel-2 L2A 2026 Cloud-Masked Composite (10 m)", 10.0, "2026 observations"),
    ]

    lut_glc = np.zeros(256, dtype=np.uint8)
    for k, v in GLC_TO_WC.items():
        lut_glc[k] = v

    timeline: list[dict[str, Any]] = []
    grids_by_year: dict[int, np.ndarray] = {}
    unavailable_years: list[dict[str, Any]] = [
        {"year": 2017, "reason": "Skipped in summary sequence (available via 2017 IO 10m / GLC_FCS30D if needed)."},
        {"year": 2024, "reason": "No free anonymous global pre-classified 10m annual LULC released yet for 2024."},
        {"year": 2025, "reason": "No free anonymous global pre-classified 10m annual LULC released yet for 2025."},
    ]

    from concurrent.futures import ThreadPoolExecutor, as_completed
    from config import MAX_IO_WORKERS

    def _run_epoch(spec: tuple[int, str, str, float, str]) -> dict[str, Any]:
        yr, kind, source_name, res_m, default_obs = spec
        obs_dates = [default_obs]
        cloud_pct = None
        conf = None

        if kind == "glc_fcs30d":
            rec = fetch_historical_glc_fcs30d(aoi, year=yr, db_path=db_path)
            raw = np.zeros((height, width), dtype=np.uint8)
            with rasterio.open(rec["file_path"]) as src:
                reproject(
                    source=rasterio.band(src, 1),
                    destination=raw,
                    src_transform=src.transform,
                    src_crs=src.crs,
                    dst_transform=utm_transform,
                    dst_crs=dst_crs,
                    src_nodata=0,
                    dst_nodata=0,
                    resampling=Resampling.nearest,
                )
            grid = np.where(inside_poly, lut_glc[raw], 0).astype(np.uint8)
        elif kind == "worldcover":
            rec = fetch_worldcover(aoi, db_path=db_path)
            raw = np.zeros((height, width), dtype=np.uint8)
            with rasterio.open(rec["file_path"]) as src:
                reproject(
                    source=rasterio.band(src, 1),
                    destination=raw,
                    src_transform=src.transform,
                    src_crs=src.crs,
                    dst_transform=utm_transform,
                    dst_crs=dst_crs,
                    src_nodata=0,
                    dst_nodata=0,
                    resampling=Resampling.nearest,
                )
            grid = np.where(inside_poly, raw, 0).astype(np.uint8)
        elif kind == "io_lulc":
            rec = fetch_io_lulc(aoi, year=yr, db_path=db_path)
            with rasterio.open(rec["file_path"]) as src:
                grid = np.where(inside_poly, src.read(1), 0).astype(np.uint8)
        else:
            rec = (
                precomputed_s2
                if precomputed_s2 is not None
                else build_sentinel2_2026_composite(aoi, db_path=db_path)
            )
            meta = rec.get("metadata") or {}
            if rec.get("status") != "ready" or not meta.get("reliable"):
                return {
                    "ok": False,
                    "year": yr,
                    "reason": meta.get("reason") or "Cloud-free 2026 Sentinel-2 coverage below validation threshold.",
                }
            with rasterio.open(rec["file_path"]) as src:
                grid = np.where(inside_poly, src.read(1), 0).astype(np.uint8)
            obs_dates = meta.get("observation_dates") or obs_dates
            cloud_pct = meta.get("cloud_cover_pct")
            conf = meta.get("mean_confidence")

        overlay_meta = export_utm_array_as_leaflet_png(
            grid,
            utm_transform,
            aoi["utm_epsg"],
            _hist_rgba,
            DATA_DIR / "outputs" / f"{aoi_id}_hist_{yr}.png",
            resampling=Resampling.nearest,
            src_nodata=0,
        )
        stats = _summarize_wc_grid(grid, inside_poly)
        return {
            "ok": True,
            "year": yr,
            "grid": grid,
            "item": {
                "year": yr,
                "source": source_name,
                "resolution_m": res_m,
                "observation_dates": obs_dates,
                "cloud_cover_pct": cloud_pct,
                "mean_confidence": conf,
                "overlay": {
                    "url": f"/api/aoi/{aoi_id}/overlays/{overlay_meta['filename']}",
                    "bounds": overlay_meta["leaflet_bounds"],
                },
                **stats,
            },
        }

    with ThreadPoolExecutor(max_workers=min(5, MAX_IO_WORKERS), thread_name_prefix="hist-io") as hpool:
        fut_map = {hpool.submit(_run_epoch, spec): spec[0] for spec in epoch_specs}
        for fut in as_completed(fut_map):
            yr = fut_map[fut]
            try:
                res = fut.result()
                if res.get("ok"):
                    grids_by_year[yr] = res["grid"]
                    timeline.append(res["item"])
                else:
                    unavailable_years.append({"year": yr, "reason": res["reason"]})
            except Exception as exc:
                unavailable_years.append({"year": yr, "reason": str(exc)})

    timeline.sort(key=lambda item: item["year"])
    unavailable_years.sort(key=lambda item: item["year"])

    conversion_summary: dict[str, Any] = {
        "available": False,
        "from_year": None,
        "to_year": None,
        "built_up_change_km2": None,
        "built_up_change_pct": None,
        "agriculture_to_built_up_km2": 0.0,
        "vegetation_to_built_up_km2": 0.0,
        "other_to_built_up_km2": 0.0,
        "note": "At least two valid historical epochs are required to compute land-use conversions.",
    }

    if len(timeline) >= 2:
        first = timeline[0]
        last = timeline[-1]
        y0, y1 = first["year"], last["year"]
        g0, g1 = grids_by_year[y0], grids_by_year[y1]
        b0, b1 = first["built_up_km2"], last["built_up_km2"]
        delta_km2 = round(b1 - b0, 4)
        pct = round((delta_km2 / b0) * 100.0, 2) if b0 > 0 else 0.0

        new_urban = (g0 != 50) & (g0 != 0) & (g1 == 50) & inside_poly
        agri_conv = round(int(np.count_nonzero(new_urban & (g0 == 40))) * PIXEL_AREA_KM2, 4)
        veg_conv = round(int(np.count_nonzero(new_urban & np.isin(g0, (10, 20, 30, 95, 100)))) * PIXEL_AREA_KM2, 4)
        other_conv = round(max(0.0, int(np.count_nonzero(new_urban)) * PIXEL_AREA_KM2 - agri_conv - veg_conv), 4)

        conversion_summary = {
            "available": True,
            "from_year": y0,
            "to_year": y1,
            "from_source": first["source"],
            "to_source": last["source"],
            "built_up_from_km2": b0,
            "built_up_to_km2": b1,
            "built_up_change_km2": delta_km2,
            "built_up_change_pct": pct,
            "agriculture_to_built_up_km2": agri_conv,
            "vegetation_to_built_up_km2": veg_conv,
            "other_to_built_up_km2": other_conv,
            "note": (
                f"Compares {y0} ({first['source']}) to {y1} ({last['source']}). "
                "When datasets differ in sensor/resolution (e.g., 30 m vs 10 m), differences include both true land change and sensor schema variance."
            ),
        }

    return {
        "aoi_id": aoi_id,
        "aoi_name": aoi["name"],
        "available": len(timeline) > 0,
        "available_years": [t["year"] for t in timeline],
        "missing_years": unavailable_years,
        "timeline": timeline,
        "conversion_summary": conversion_summary,
        "backtest_validation": _compute_historical_backtest(grids_by_year, timeline, inside_poly, utm_transform),
        "limitations": [
            "Annual observations do not exist for every calendar year across all sensors without paid APIs; missing years (including 2024–2025 pre-classified maps) are shown explicitly.",
            "GLC_FCS30D epochs (2016, 2019) have 30 m pixels while WorldCover (2021), Impact Observatory LULC (2023), and Sentinel-2 L2A (2026) use 10 m pixels.",
        ],
    }


def analyze_historical_ghsl(aoi: dict[str, Any]) -> dict[str, Any]:
    """Compute built-up surface trend from cached historical GeoTIFFs for this AOI."""
    aoi_id = aoi["aoi_id"]
    hist_dir = DATA_DIR / "historical"
    all_tifs = sorted(hist_dir.glob("*.tif")) if hist_dir.is_dir() else []
    tif_files = [
        p for p in all_tifs
        if ("glc_fcs30d" not in p.stem.lower()) or p.name.startswith(f"{aoi_id}_")
    ]
    if not tif_files:
        return {
            "aoi_id": aoi_id,
            "available": False,
            "epochs": [],
            "note": "No cached historical GeoTIFFs found yet. Run Historical Analysis to stream 2016-2026 epochs.",
        }

    width, height, utm_transform = compute_aoi_utm_grid(aoi)
    dst_crs = f"EPSG:{aoi['utm_epsg']}"
    inside_poly = _aoi_polygon_utm_mask(aoi, width, height, utm_transform)

    epochs: list[dict[str, Any]] = []
    for tif_path in tif_files:
        match = re.search(r"(19\d{2}|20\d{2})", tif_path.stem)
        year = int(match.group(1)) if match else tif_path.stem
        is_glc = "glc_fcs30d" in tif_path.stem.lower()
        try:
            with rasterio.open(tif_path) as src:
                if is_glc:
                    arr = np.zeros((height, width), dtype=np.uint8)
                    reproject(
                        source=rasterio.band(src, 1),
                        destination=arr,
                        src_transform=src.transform,
                        src_crs=src.crs,
                        dst_transform=utm_transform,
                        dst_crs=dst_crs,
                        src_nodata=src.nodata if src.nodata is not None else 0,
                        dst_nodata=0,
                        resampling=Resampling.nearest,
                    )
                    built_px = int(np.count_nonzero((arr == 190) & inside_poly))
                else:
                    arr = np.zeros((height, width), dtype=np.float32)
                    reproject(
                        source=rasterio.band(src, 1),
                        destination=arr,
                        src_transform=src.transform,
                        src_crs=src.crs,
                        dst_transform=utm_transform,
                        dst_crs=dst_crs,
                        src_nodata=src.nodata,
                        dst_nodata=0.0,
                        resampling=Resampling.bilinear,
                    )
                    max_val = float(np.nanmax(arr)) if arr.size else 0.0
                    built_px = int(np.count_nonzero((arr >= (2000.0 if max_val > 1.5 else 0.2)) & inside_poly))
            epochs.append({"year": str(year), "built_up_km2": round(built_px * PIXEL_AREA_KM2, 4), "source_file": tif_path.name})
        except Exception:
            continue

    epochs.sort(key=lambda e: str(e["year"]))
    return {
        "aoi_id": aoi_id,
        "available": len(epochs) > 0,
        "epochs": epochs,
        "note": "Computed from cached historical built-up rasters.",
    }
