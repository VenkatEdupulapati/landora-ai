"""HTML and Markdown report generation for completed urban growth simulations."""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any

from db import (
    DATA_DIR,
    DB_PATH,
    get_latest_future_simulation,
    get_latest_simulation_run,
    save_simulation_run,
)
from services.landuse_service import analyze_baseline_landuse
from services.simulation_service import SIMULATION_DISCLAIMER
from services.storage_service import archive_artifact_if_enabled


def build_markdown_report(
    aoi: dict[str, Any],
    landuse: dict[str, Any],
    run: dict[str, Any],
    future_sim: dict[str, Any] | None = None,
) -> str:
    """Render a clean Markdown report summarizing baseline land use and scenarios."""
    weights = run["weights"]
    scenarios = run["scenarios"]
    comparison = run["summary"].get("comparison", [])
    suit_summary = run["summary"].get("suitability_summary", {})
    terrain = landuse.get("terrain")
    base_year = landuse.get("baseline_year", 2026)
    base_source = landuse.get("baseline_source", f"Observed Baseline ({base_year})")
    b_qual = landuse.get("baseline_quality") or {}

    lines = [
        "# Landora Ai – Urban Growth & Land-Use Simulation Report",
        "",
        f"**Study Area:** {aoi['name']} (`{aoi['aoi_id']}`)",
        f"**Center Coordinates:** `{aoi['center_lat']}, {aoi['center_lon']}` (EPSG:4326)",
        f"**Metric Grid & CRS:** {aoi['width_km']} km × {aoi['height_km']} km (`{aoi['area_km2']} km²`) in `{aoi['utm_zone_label']}` (`EPSG:{aoi['utm_epsg']}`)",
        f"**Simulation Run ID:** `{run['run_id']}` • Generated: `{run['created_at']}`",
        "",
        "## 1. Data Sources Used",
        f"- **Baseline Land Cover ({base_year}):** {base_source} (Dates: {', '.join(b_qual.get('observation_dates', []))}; Valid coverage: `{b_qual.get('valid_coverage_pct', 100)}%`).",
        "- **OpenStreetMap (Overpass API):** Road network, water bodies/waterways, and building footprints.",
    ]
    if terrain:
        lines.append(
            f"- **Copernicus DEM GLO-30 (30 m):** Elevation (`{terrain['min_elevation_m']} m` to `{terrain['max_elevation_m']} m`) and terrain slope (`mean {terrain['mean_slope_deg']}°`)."
        )

    lines.extend(
        [
            "",
            f"## 2. Existing Land-Use Breakdown ({base_year})",
            "| Category | Area (km²) | Share (%) |",
            "| :--- | ---: | ---: |",
        ]
    )
    for g in landuse["groups"]:
        lines.append(f"| {g['group']} | {g['area_km2']} | {g['percent']}% |")

    lines.extend(
        [
            "",
            "## 3. Suitability Model Configuration",
            f"- **Road Proximity Weight:** {round(weights.get('road_proximity', 0) * 100, 1)}%",
            f"- **Urban Adjacency Weight:** {round(weights.get('urban_proximity', 0) * 100, 1)}%",
            f"- **Land-Cover Developability Weight:** {round(weights.get('landcover_suitability', 0) * 100, 1)}%",
            f"- **Terrain Slope Weight:** {round(weights.get('terrain_slope', 0) * 100, 1)}%",
            f"- **Total Developable Land:** `{suit_summary.get('developable_area_km2', 0)} km²` (Mean Suitability: `{suit_summary.get('mean_suitability', 0)}`)",
            "",
            "## 4. Scenario Comparison & Environmental Impact",
            "| Scenario | Existing Urban | New Expansion | Future Total | Future % | Cropland Lost | Tree Cover Lost | Total Vegetation Lost | Pressure |",
            "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |",
        ]
    )
    for row in comparison:
        lines.append(
            f"| {row['scenario']} | {row['existing_urban_km2']} km² | +{row['new_urban_km2']} km² | "
            f"{row['future_total_urban_km2']} km² | {row['future_urban_share_pct']}% | "
            f"{row['cropland_lost_km2']} km² | {row['tree_cover_lost_km2']} km² | "
            f"{row['total_vegetation_lost_km2']} km² | {row['environmental_pressure']} |"
        )

    lines.extend(["", "## 5. Detailed Conversion Highlights"])
    for key in ("low", "medium", "high"):
        sc = scenarios.get(key)
        if not sc:
            continue
        imp = sc["impacts"]
        lines.append(
            f"- **{sc['label']} (+{sc['configured_growth_pct']}%):** Adds `{sc['new_urban_km2']} km²` new urban land; "
            f"consumes `{imp['cropland_loss_pct']}%` of baseline cropland and `{imp['vegetation_loss_pct']}%` of baseline vegetation."
        )

    if future_sim:
        if future_sim.get("year_comparison"):
            lines.extend(
                [
                    "",
                    f"## 6. Cumulative Year-Wise Projections ({base_year} Baseline → Target Years)",
                    "| Scenario | Year | Built-up (km²) | Built-up Δ (%) | Agriculture (km²) | Vegetation (km²) | Water (km²) |",
                    "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
                ]
            )
            for row in future_sim["year_comparison"]:
                lines.append(
                    f"| {row['scenario']} | {row['year']} | {row['built_up_km2']} | "
                    f"+{row['built_up_change_pct']}% | {row['agriculture_km2']} | "
                    f"{row['vegetation_km2']} | {row['water_km2']} |"
                )
        elif future_sim.get("urban_expansion"):
            ue = future_sim["urban_expansion"]
            ei = future_sim.get("environmental_impact", {})
            lc_chg = future_sim.get("landuse_changes", {})
            lines.extend(
                [
                    "",
                    f"## 6. Year-Based Urban Growth Simulation ({future_sim.get('year')})",
                    f"- **Year Label:** {future_sim.get('year_label', '')}",
                    f"- **Existing Built-up ({base_year}):** `{ue['existing_built_up_km2']} km²`",
                    f"- **Simulated Built-up ({future_sim.get('year')}):** `{ue['future_built_up_km2']} km²` (+{ue['newly_developed_km2']} km², +{ue['percentage_increase']}%)",
                    f"- **Forest Change:** `{ei.get('forest_change_km2', 0)} km²` ({ei.get('forest_change_pct', 0)}%)",
                    f"- **Agriculture Change:** `{ei.get('agriculture_change_km2', 0)} km²` ({ei.get('agriculture_change_pct', 0)}%)",
                    f"- **Vegetation Change:** `{ei.get('vegetation_change_km2', 0)} km²` ({ei.get('vegetation_change_pct', 0)}%)",
                    f"- **Water Area Preserved:** `{ei.get('water_area_km2', 0)} km²` ({ei.get('water_change_pct', 0)}% change)",
                    f"- **Restricted Areas Preserved:** `{ei.get('restricted_areas_preserved_km2', 0)} km²`",
                ]
            )
            transitions = lc_chg.get("transitions") or []
            if transitions:
                lines.extend(["", "### Top Land-Cover Transitions", "| From | To | Area (km²) |", "| :--- | :--- | ---: |"])
                for tr in transitions[:8]:
                    lines.append(f"| {tr.get('from', '')} | {tr.get('to', '')} | {tr.get('area_km2', 0)} |")

    lines.extend(
        [
            "",
            "## 7. Important Limitations & Disclaimer",
            f"> {SIMULATION_DISCLAIMER}",
            "",
        ]
    )
    return "\n".join(lines)


def build_html_report(
    aoi: dict[str, Any],
    landuse: dict[str, Any],
    run: dict[str, Any],
    future_sim: dict[str, Any] | None = None,
) -> str:
    """Render a standalone print-ready HTML report (printable to PDF from any browser)."""
    esc = html.escape
    weights = run["weights"]
    comparison = run["summary"].get("comparison", [])
    suit_summary = run["summary"].get("suitability_summary", {})
    terrain = landuse.get("terrain")

    group_rows = "".join(
        f"<tr><td>{esc(g['group'])}</td><td>{g['area_km2']} km²</td><td>{g['percent']}%</td></tr>"
        for g in landuse["groups"]
    )
    comp_rows = "".join(
        f"<tr>"
        f"<td><strong>{esc(r['scenario'])}</strong></td>"
        f"<td>{r['existing_urban_km2']} km²</td>"
        f"<td>+{r['new_urban_km2']} km²</td>"
        f"<td>{r['future_total_urban_km2']} km²</td>"
        f"<td>{r['future_urban_share_pct']}%</td>"
        f"<td>{r['cropland_lost_km2']} km²</td>"
        f"<td>{r['tree_cover_lost_km2']} km²</td>"
        f"<td>{r['total_vegetation_lost_km2']} km²</td>"
        f"<td>{esc(r['environmental_pressure'])}</td>"
        f"</tr>"
        for r in comparison
    )

    terrain_html = (
        f"<li><strong>Copernicus DEM 30m:</strong> Elevation {terrain['min_elevation_m']} m to {terrain['max_elevation_m']} m (mean slope {terrain['mean_slope_deg']}°)</li>"
        if terrain
        else "<li><strong>Copernicus DEM 30m:</strong> Not available for this area</li>"
    )

    future_section_html = ""
    base_year = landuse.get("baseline_year", 2026)
    base_source = landuse.get("baseline_source", f"Observed Baseline ({base_year})")
    b_qual = landuse.get("baseline_quality") or {}
    if future_sim:
        if future_sim.get("year_comparison"):
            f_rows = "".join(
                f"<tr>"
                f"<td><strong>{esc(r['scenario'])}</strong></td>"
                f"<td>{r['year']}</td>"
                f"<td>{r['built_up_km2']} km²</td>"
                f"<td>+{r['built_up_change_pct']}%</td>"
                f"<td>{r['agriculture_km2']} km² ({r['agriculture_change_pct']}%)</td>"
                f"<td>{r['vegetation_km2']} km² ({r['vegetation_change_pct']}%)</td>"
                f"<td>{r['water_km2']} km² ({r['water_change_pct']}%)</td>"
                f"</tr>"
                for r in future_sim["year_comparison"]
            )
            future_section_html = f"""
  <h2>5. Cumulative Year-Wise Urban Growth Projections</h2>
  <table>
    <thead>
      <tr>
        <th>Scenario</th><th>Year</th><th>Built-up</th><th>Built-up Change</th>
        <th>Agriculture</th><th>Vegetation</th><th>Water (Protected)</th>
      </tr>
    </thead>
    <tbody>{f_rows}</tbody>
  </table>"""
        elif future_sim.get("urban_expansion"):
            ue = future_sim["urban_expansion"]
            ei = future_sim.get("environmental_impact", {})
            lc_chg = future_sim.get("landuse_changes", {})
            trans_rows = "".join(
                f"<tr><td>{esc(str(tr.get('from', '')))}</td><td>{esc(str(tr.get('to', '')))}</td><td>{tr.get('area_km2', 0)} km²</td></tr>"
                for tr in (lc_chg.get("transitions") or [])[:8]
            )
            trans_tbl = (
                f"<table><thead><tr><th>From</th><th>To</th><th>Area</th></tr></thead><tbody>{trans_rows}</tbody></table>"
                if trans_rows
                else ""
            )
            future_section_html = f"""
  <h2>5. Year-Based Urban Growth Simulation ({esc(str(future_sim.get('year', '')))})</h2>
  <ul>
    <li><strong>Classification:</strong> {esc(str(future_sim.get('year_label', '')))}</li>
    <li><strong>Existing Built-up ({base_year}):</strong> {ue['existing_built_up_km2']} km²</li>
    <li><strong>Simulated Built-up ({esc(str(future_sim.get('year', '')))}):</strong> {ue['future_built_up_km2']} km² (+{ue['newly_developed_km2']} km², +{ue['percentage_increase']}%)</li>
    <li><strong>Forest Change:</strong> {ei.get('forest_change_km2', 0)} km² ({ei.get('forest_change_pct', 0)}%)</li>
    <li><strong>Agriculture Change:</strong> {ei.get('agriculture_change_km2', 0)} km² ({ei.get('agriculture_change_pct', 0)}%)</li>
    <li><strong>Vegetation Change:</strong> {ei.get('vegetation_change_km2', 0)} km² ({ei.get('vegetation_change_pct', 0)}%)</li>
    <li><strong>Water Preserved:</strong> {ei.get('water_area_km2', 0)} km² ({ei.get('water_change_pct', 0)}% change)</li>
    <li><strong>Restricted Areas Preserved:</strong> {ei.get('restricted_areas_preserved_km2', 0)} km²</li>
  </ul>
  {trans_tbl}"""

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Urban Growth Report — {esc(aoi['name'])}</title>
  <style>
    body {{ font-family: "Segoe UI", system-ui, sans-serif; color: #0f172a; max-width: 960px; margin: 28px auto; padding: 0 20px; line-height: 1.5; }}
    .head {{ display: flex; justify-content: space-between; align-items: start; border-bottom: 2px solid #e2e8f0; padding-bottom: 14px; margin-bottom: 20px; }}
    h1 {{ margin: 0 0 6px; font-size: 1.5rem; }}
    h2 {{ margin-top: 24px; font-size: 1.1rem; border-left: 4px solid #1d4ed8; padding-left: 10px; }}
    .meta {{ color: #475569; font-size: 0.9rem; }}
    .print-btn {{ background: #1d4ed8; color: #fff; border: none; border-radius: 8px; padding: 8px 14px; font-weight: 600; cursor: pointer; }}
    table {{ width: 100%; border-collapse: collapse; margin-top: 10px; font-size: 0.9rem; }}
    th, td {{ border: 1px solid #cbd5e1; padding: 8px 10px; text-align: left; }}
    th {{ background: #f8fafc; }}
    .disclaimer {{ margin-top: 22px; background: #eff6ff; border: 1px solid #bfdbfe; padding: 12px 14px; border-radius: 8px; color: #1e3a8a; font-size: 0.9rem; }}
    @media print {{ .print-btn {{ display: none; }} body {{ margin: 0; }} }}
  </style>
</head>
<body>
  <div class="head">
    <div>
      <h1>Landora Ai – Urban Growth &amp; Land-Use Simulation Report</h1>
      <div class="meta">
        <strong>Study Area:</strong> {esc(aoi['name'])} ({esc(aoi['aoi_id'])})<br />
        <strong>Center:</strong> {aoi['center_lat']}, {aoi['center_lon']} • <strong>Extent:</strong> {aoi['width_km']} km × {aoi['height_km']} km ({aoi['area_km2']} km²)<br />
        <strong>Projection:</strong> {esc(aoi['utm_zone_label'])} (EPSG:{aoi['utm_epsg']}) • <strong>Run ID:</strong> {esc(run['run_id'])}
      </div>
    </div>
    <button class="print-btn" onclick="window.print()">Print / Save PDF</button>
  </div>

  <h2>1. Real Geospatial Datasets</h2>
  <ul>
    <li><strong>Baseline Land Cover ({base_year}):</strong> {esc(str(base_source))} (Valid coverage: {b_qual.get('valid_coverage_pct', 100)}%)</li>
    <li><strong>OpenStreetMap (Overpass API):</strong> {landuse['osm_counts'].get('roads', 0)} roads, {landuse['osm_counts'].get('water', 0)} water features, {landuse['osm_counts'].get('buildings', 0)} building footprints</li>
    {terrain_html}
  </ul>

  <h2>2. Baseline Land-Use Composition ({base_year})</h2>
  <table>
    <thead><tr><th>Land-Use Group</th><th>Area</th><th>Share</th></tr></thead>
    <tbody>{group_rows}</tbody>
  </table>

  <h2>3. GIS Weighted Suitability Parameters</h2>
  <ul>
    <li><strong>Road Proximity:</strong> {round(weights.get('road_proximity', 0) * 100, 1)}%</li>
    <li><strong>Existing Urban Adjacency:</strong> {round(weights.get('urban_proximity', 0) * 100, 1)}%</li>
    <li><strong>Land-Cover Developability:</strong> {round(weights.get('landcover_suitability', 0) * 100, 1)}%</li>
    <li><strong>Terrain Slope (DEM):</strong> {round(weights.get('terrain_slope', 0) * 100, 1)}%</li>
    <li><strong>Developable Land Available:</strong> {suit_summary.get('developable_area_km2', 0)} km² (Mean Suitability: {suit_summary.get('mean_suitability', 0)})</li>
  </ul>

  <h2>4. Scenario Comparison &amp; Environmental Impact</h2>
  {f'''<table>
    <thead>
      <tr>
        <th>Scenario</th><th>Existing Urban</th><th>New Expansion</th><th>Future Total</th>
        <th>Share</th><th>Cropland Lost</th><th>Tree Cover Lost</th><th>All Vegetation Lost</th><th>Pressure</th>
      </tr>
    </thead>
    <tbody>{comp_rows}</tbody>
  </table>''' if comp_rows else '<p class="meta">See Section 5 below for detailed target-year urban expansion and land-cover transitions.</p>'}
  {future_section_html}

  <div class="disclaimer">
    <strong>Disclaimer:</strong> {esc(SIMULATION_DISCLAIMER)}
  </div>
</body>
</html>
"""


def generate_aoi_report(
    aoi: dict[str, Any],
    fmt: str = "html",
    db_path: Path = DB_PATH,
) -> tuple[str, str]:
    """Generate and persist HTML or Markdown report for the latest simulation run."""
    aoi_id = aoi["aoi_id"]
    run = get_latest_simulation_run(aoi_id, db_path=db_path)
    future_record = get_latest_future_simulation(aoi_id, db_path=db_path)
    future_sim = future_record["results"] if future_record else None
    if run is None and future_sim is None:
        raise FileNotFoundError(
            "No simulation run found for this study area yet. Run Growth Simulation first."
        )

    has_legacy_run = run is not None
    if run is None and future_sim is not None:
        # Build lightweight summary when user ran single-year or future prediction workflow.
        run = {
            "run_id": future_sim.get("sim_id") or future_sim.get("prediction_id", "pred"),
            "created_at": "",
            "weights": future_sim["suitability"]["normalized_weights"],
            "scenarios": {},
            "summary": {
                "comparison": [],
                "suitability_summary": {
                    "developable_area_km2": future_sim["suitability"]["developable_area_km2"],
                    "mean_suitability": future_sim["suitability"]["mean_suitability"],
                },
            },
        }

    landuse = analyze_baseline_landuse(aoi, db_path=db_path)
    fmt_clean = fmt.lower().strip()
    if fmt_clean not in ("html", "markdown", "md"):
        raise ValueError("Report format must be 'html' or 'markdown'.")

    if fmt_clean in ("markdown", "md"):
        content = build_markdown_report(aoi, landuse, run, future_sim=future_sim)
        out_path = DATA_DIR / "outputs" / f"{aoi_id}_report.md"
        media_type = "text/markdown"
    else:
        content = build_html_report(aoi, landuse, run, future_sim=future_sim)
        out_path = DATA_DIR / "outputs" / f"{aoi_id}_report.html"
        media_type = "text/html"

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(content, encoding="utf-8")
    archive_artifact_if_enabled(out_path, f"outputs/{out_path.name}")
    if has_legacy_run:
        save_simulation_run(
            run_id=run["run_id"],
            aoi_id=aoi_id,
            weights=run["weights"],
            scenarios=run["scenarios"],
            summary=run["summary"],
            report_path=str(out_path),
            db_path=db_path,
        )
    return content, media_type
