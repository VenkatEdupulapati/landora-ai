"""Automatic 9-point pre-delivery validation checks for GIS classification, symbols, and predictions."""

from __future__ import annotations

from typing import Any

import numpy as np
import rasterio
from pyproj import Transformer
from shapely.geometry import Point, shape
from shapely.prepared import prep

from services.symbol_service import CAT_ORDER, _CODE_LUT

KNOWN_VALID_CODES = {0, 10, 20, 30, 40, 50, 51, 52, 53, 60, 70, 80, 90, 95, 100}


def validate_prediction_integrity(
    aoi: dict[str, Any],
    baseline_grid: np.ndarray,
    sim_grid: np.ndarray,
    inside_poly: np.ndarray,
    utm_transform: rasterio.Affine,
    baseline_year: int,
    target_year: int,
    is_simulated: bool,
    baseline_quality: dict[str, Any],
    landuse_summary: dict[str, Any],
    symbols_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run all 9 Part-9 data integrity checks before returning simulation or baseline results."""
    checks: list[dict[str, Any]] = []
    critical_errors: list[str] = []
    warnings: list[str] = []

    inside_vals_base = baseline_grid[inside_poly]
    inside_vals_sim = sim_grid[inside_poly]
    valid_px = int(np.count_nonzero(inside_vals_base))
    total_px = int(inside_vals_base.size)
    cov_pct = round((valid_px / max(1, total_px)) * 100.0, 2)

    # 1. Raster overlap with selected polygon
    overlap_ok = total_px > 0 and valid_px > 0 and cov_pct >= 50.0
    checks.append({
        "id": "raster_overlap",
        "label": "Polygon Raster Overlap",
        "passed": overlap_ok,
        "detail": f"{cov_pct}% valid coverage ({valid_px}/{total_px} pixels inside polygon).",
    })
    if not overlap_ok:
        critical_errors.append(f"Insufficient valid raster overlap inside polygon ({cov_pct}%).")

    # 2. Valid raster values
    u_sim = {int(v) for v in np.unique(inside_vals_sim)}
    unknown_codes = sorted(u_sim - KNOWN_VALID_CODES)
    vals_ok = len(unknown_codes) == 0
    checks.append({
        "id": "valid_raster_codes",
        "label": "Valid Raster Codes",
        "passed": vals_ok,
        "detail": "All pixel codes match canonical WorldCover/Simulation schema." if vals_ok else f"Unexpected codes: {unknown_codes}",
    })
    if not vals_ok:
        critical_errors.append(f"Invalid unmapped raster pixel codes detected: {unknown_codes}")

    # 3. Class mapping preservation (Forest 10, Shrubland 20, Grassland 30 preserved separately)
    distinct_lut_ok = bool(
        int(_CODE_LUT[10]) != int(_CODE_LUT[20])
        and int(_CODE_LUT[20]) != int(_CODE_LUT[30])
        and int(_CODE_LUT[10]) != int(_CODE_LUT[30])
        and int(_CODE_LUT[50]) != int(_CODE_LUT[51])
    )
    checks.append({
        "id": "class_mapping",
        "label": "Distinct Class Separation",
        "passed": distinct_lut_ok,
        "detail": "Forest, Shrubland, Grassland, Agriculture, Water, Bare, Existing & Simulated Built-up remain distinct.",
    })
    if not distinct_lut_ok:
        critical_errors.append("Land-cover lookup collapses distinct vegetation or built-up classes.")

    # 4. Mathematical consistency (sum of valid classified categories ~ 100%)
    pred_cats = landuse_summary.get("predicted") or []
    sum_pct = round(sum(float(c.get("percent", 0.0)) for c in pred_cats), 2)
    math_ok = valid_px == 0 or (98.5 <= sum_pct <= 101.5)
    checks.append({
        "id": "percentage_consistency",
        "label": "Area & Percentage Consistency",
        "passed": math_ok,
        "detail": f"Valid classified category percentages sum to {sum_pct}%.",
    })
    if not math_ok:
        warnings.append(f"Valid category percentages sum to {sum_pct}% (expected ~100%).")

    # 5 & 6 & 8. Symbol containment, symbol-vs-raster match, and NoData exclusion
    sym_inside_ok = True
    sym_match_ok = True
    nodata_excl_ok = True
    sym_count = 0
    if symbols_payload and symbols_payload.get("symbols"):
        syms = symbols_payload["symbols"]
        sym_count = len(syms)
        poly_geom = prep(shape(aoi["geojson"]["features"][0]["geometry"]).buffer(0.00020))
        to_utm = Transformer.from_crs("EPSG:4326", f"EPSG:{aoi['utm_epsg']}", always_xy=True)
        h, w = sim_grid.shape
        for s in syms:
            if not poly_geom.contains(Point(s["lon"], s["lat"])):
                sym_inside_ok = False
                break
            ux, uy = to_utm.transform(s["lon"], s["lat"])
            r, c = rasterio.transform.rowcol(utm_transform, ux, uy)
            if not (0 <= r < h and 0 <= c < w):
                sym_inside_ok = False
                break
            pix_val = int(sim_grid[r, c])
            if pix_val == 0:
                nodata_excl_ok = False
                sym_match_ok = False
                break
            expected_cat = CAT_ORDER[int(_CODE_LUT[pix_val])]
            if expected_cat != s.get("sim_category"):
                sym_match_ok = False
                break

    checks.append({
        "id": "symbols_inside_polygon",
        "label": "Symbol Boundary Containment",
        "passed": sym_inside_ok,
        "detail": f"All {sym_count} sampled symbols verified inside confirmed polygon.",
    })
    checks.append({
        "id": "symbol_raster_match",
        "label": "Symbol-Raster Identity",
        "passed": sym_match_ok,
        "detail": f"Every sampled icon matches the exact classified raster cell at its coordinates.",
    })

    # 7. Baseline vs Future dataset separation
    base_has_sim_codes = bool(np.any(np.isin(inside_vals_base, (51, 52, 53))))
    if is_simulated:
        sep_ok = (not base_has_sim_codes) and (target_year > baseline_year)
    else:
        sep_ok = not base_has_sim_codes
    checks.append({
        "id": "baseline_future_separation",
        "label": "Baseline vs Future Isolation",
        "passed": sep_ok,
        "detail": f"Baseline ({baseline_year}) has 0 synthetic codes; Target={target_year}.",
    })
    if not sep_ok:
        critical_errors.append("Baseline and future simulated codes are improperly mixed.")

    # 8. NoData pixels excluded properly
    outside_has_data = bool(np.any(sim_grid[~inside_poly] != 0))
    nodata_final_ok = nodata_excl_ok and (not outside_has_data)
    checks.append({
        "id": "nodata_excluded",
        "label": "NoData & Exterior Exclusion",
        "passed": nodata_final_ok,
        "detail": "Zero exterior pixels included and zero symbols placed on NoData cells.",
    })

    # 9. Observation date integrity
    obs_dates = baseline_quality.get("observation_dates") or []
    is_2026 = bool(baseline_quality.get("is_2026_validated", False))
    dates_ok = len(obs_dates) > 0 and (
        baseline_year != 2026 or (is_2026 and any(str(d).startswith("2026") for d in obs_dates))
    )
    checks.append({
        "id": "observation_dates",
        "label": "Observation Date Integrity",
        "passed": dates_ok,
        "detail": f"Observed dates match baseline {baseline_year}: {', '.join(obs_dates[:4])}",
    })
    if not dates_ok:
        critical_errors.append("Observation dates do not match the declared baseline year.")

    mean_conf = baseline_quality.get("mean_confidence")
    low_conf_pct = baseline_quality.get("low_confidence_pct")
    if mean_conf is not None and mean_conf < 0.55:
        warnings.append(f"Moderate/low classification confidence ({round(mean_conf * 100)}%). Treat ambiguous cells carefully.")
    if low_conf_pct is not None and low_conf_pct >= 20.0:
        warnings.append(f"{low_conf_pct}% of pixels have low spectral or multi-source agreement (<55%).")

    passed = bool(len(critical_errors) == 0 and all(bool(c["passed"]) for c in checks if c["id"] != "percentage_consistency"))
    return {
        "passed": passed,
        "checks_passed": int(sum(1 for c in checks if c["passed"])),
        "total_checks": int(len(checks)),
        "checks": [{**ck, "passed": bool(ck["passed"])} for ck in checks],
        "critical_errors": critical_errors,
        "warnings": warnings,
    }
