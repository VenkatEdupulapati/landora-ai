import { useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  BarChart3,
  ChevronDown,
  FileText,
  Layers,
  Leaf,
  MapPin,
  ShieldCheck,
  TrendingUp,
} from "lucide-react";
import { apiUrl } from "../services/api.js";
import PlotlyChart from "./PlotlyChart.jsx";
import AnimatedNumber from "./ui/AnimatedNumber.jsx";
import { MotionButton, PAGE_EASE, PredictionSkeleton } from "./ui/MotionPrimitives.jsx";

function AccordionSection({ id, title, icon: Icon, openId, onToggle, children }) {
  const isOpen = openId === id;
  return (
    <div className="accordion-item">
      <button
        type="button"
        className={`accordion-trigger ${isOpen ? "open" : ""}`}
        onClick={() => onToggle(isOpen ? "" : id)}
        aria-expanded={isOpen}
      >
        <span className="title-with-icon">
          {Icon && <Icon size={16} className="accent-cyan" />}
          <span>{title}</span>
        </span>
        <ChevronDown
          size={16}
          style={{
            transform: isOpen ? "rotate(180deg)" : "rotate(0deg)",
            transition: "transform 0.2s ease",
          }}
        />
      </button>
      <AnimatePresence initial={false}>
        {isOpen && (
          <motion.div
            initial={{ opacity: 0, height: 0 }}
            animate={{ opacity: 1, height: "auto" }}
            exit={{ opacity: 0, height: 0 }}
            transition={{ duration: 0.22, ease: PAGE_EASE }}
            style={{ overflow: "hidden" }}
          >
            <div className="accordion-body">{children}</div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}

export default function PredictionResults({
  prediction,
  loading = false,
  theme = "dark",
  onSelectSuitabilityMap,
  onResetToMap,
  onOpenReportModal,
  onOpenAnalytics,
}) {
  const [openSection, setOpenSection] = useState("landuse");

  if (loading) {
    return <PredictionSkeleton />;
  }

  if (!prediction) return null;

  const {
    aoi,
    year,
    baseline_year,
    baseline_source,
    baseline_quality,
    horizon_years,
    year_label,
    is_simulated,
    landuse_summary,
    urban_expansion,
    landuse_changes,
    environmental_impact,
    suitability,
    prediction_details,
    validation_checks,
  } = prediction;

  const baseYear = baseline_year || prediction_details?.baseline_year || 2026;
  const baselineCats = landuse_summary.baseline || landuse_summary.baseline_2021 || [];
  const predictedCats = landuse_summary.predicted || [];
  const bQual = baseline_quality || prediction_details?.baseline_quality || {};
  const unclassifiedInfo = landuse_summary?.unclassified || {};
  const valChecks = validation_checks || {};

  return (
    <motion.div
      initial={{ opacity: 0, y: 12 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.28, ease: PAGE_EASE }}
      className="results-stack"
    >
      <section className="saas-card">
        <div className="card-head-row wrap-gap">
          <div>
            <h3>Simulation Results — {year}</h3>
            <p className="muted-sm">{year_label}</p>
          </div>
          <div className="export-actions">
            {onOpenAnalytics && (
              <MotionButton variant="accent" size="sm" onClick={onOpenAnalytics}>
                <BarChart3 size={14} />
                Analytics &amp; Insights
              </MotionButton>
            )}
            {onResetToMap && (
              <MotionButton variant="secondary" size="sm" onClick={onResetToMap}>
                Change Polygon / Location
              </MotionButton>
            )}
            {onOpenReportModal && (
              <MotionButton variant="secondary" size="sm" onClick={onOpenReportModal}>
                <FileText size={14} />
                Preview Report
              </MotionButton>
            )}
            <a
              href={apiUrl(`/api/aoi/${aoi.aoi_id}/report?format=html`)}
              target="_blank"
              rel="noreferrer"
              className="btn btn-primary btn-sm"
            >
              Printable HTML
            </a>
          </div>
        </div>

        <div className="kpi-grid-4">
          <div className="kpi-tile">
            <span>Selected Polygon</span>
            <strong>
              <AnimatedNumber value={prediction_details.polygon_area_km2} decimals={2} suffix=" km²" />
            </strong>
            <small>
              {prediction_details.selected_location} • EPSG:{prediction_details.utm_epsg}
            </small>
          </div>

          <div className="kpi-tile">
            <span>Target Year (Scenario)</span>
            <strong>{year}</strong>
            <small>
              +{horizon_years} yrs from {baseYear} baseline
            </small>
          </div>

          <div className="kpi-tile">
            <span>Built-up Area ({year})</span>
            <strong>
              <AnimatedNumber value={urban_expansion.future_built_up_km2} decimals={2} suffix=" km²" />
            </strong>
            <small>
              +{urban_expansion.newly_developed_km2} km² (+{urban_expansion.percentage_increase}%)
            </small>
          </div>

          <div className="kpi-tile">
            <span>Water Protected</span>
            <strong>
              <AnimatedNumber value={environmental_impact.water_area_km2} decimals={2} suffix=" km²" />
            </strong>
            <small>{environmental_impact.water_change_pct}% change inside polygon</small>
          </div>
        </div>

        <div className="disclaimer-box" style={{ marginTop: 14 }}>
          <ShieldCheck size={16} className="accent-cyan shrink-0" />
          <div>
            <strong>Baseline &amp; Quality:</strong> Active baseline is{" "}
            <strong>{baseline_source || `${baseYear} Observation`}</strong> (Res:{" "}
            {bQual.resolution_m ?? 10} m • Valid coverage: {bQual.valid_coverage_pct ?? 100}% • Missing:{" "}
            {bQual.missing_pixels_pct ?? 0}%
            {bQual.mean_confidence !== null && bQual.mean_confidence !== undefined
              ? ` • Confidence: ${Math.round(bQual.mean_confidence * 100)}% (Uncertain: ${
                  bQual.low_confidence_pct ?? 0
                }%)`
              : ""}
            {bQual.observation_dates?.length
              ? ` • Dates: ${bQual.observation_dates.join(", ")}`
              : ""}
            ). {prediction_details.disclaimer}
          </div>
        </div>

        {valChecks.total_checks > 0 && (
          <div
            className={valChecks.passed ? "baseline-ok-box" : "baseline-fallback-box"}
            style={{ marginTop: 10 }}
          >
            <div className="card-head-row" style={{ marginBottom: 4 }}>
              <strong style={{ fontSize: "0.8rem" }}>
                {valChecks.passed
                  ? `Automatic GIS Validation Passed (${valChecks.checks_passed}/${valChecks.total_checks} checks)`
                  : `Data Quality Validation Flagged Issues (${valChecks.checks_passed}/${valChecks.total_checks})`}
              </strong>
              <span className={`pill-tag ${valChecks.passed ? "pill-teal" : "pill-amber"}`}>
                {valChecks.passed ? "Verified Pipeline" : "Review Quality"}
              </span>
            </div>
            {valChecks.critical_errors?.length > 0 && (
              <p className="muted-sm" style={{ color: "#f87171", marginBottom: 4 }}>
                {valChecks.critical_errors.join(" ")}
              </p>
            )}
            <div className="validation-pills-row">
              {(valChecks.checks || []).map((ck) => (
                <span
                  key={ck.id}
                  className={`pill-tag ${ck.passed ? "pill-teal" : "pill-amber"}`}
                  title={ck.detail}
                >
                  {ck.passed ? "✓" : "!"} {ck.label}
                </span>
              ))}
            </div>
          </div>
        )}
      </section>

      <section className="accordion-list">
        <AccordionSection
          id="landuse"
          title="1. Land-Use Distribution & Summary"
          icon={Layers}
          openId={openSection}
          onToggle={setOpenSection}
        >
          <p className="muted-sm" style={{ marginBottom: 10 }}>
            Area distribution across{" "}
            <strong>
              {landuse_summary.valid_classified_area_km2 ?? prediction_details.polygon_area_km2} km²
            </strong>{" "}
            of valid classified pixels inside your {prediction_details.polygon_area_km2} km² polygon (
            {baseYear} baseline vs {year} scenario; valid categories sum to 100%).
            {unclassifiedInfo.area_km2 > 0
              ? ` Unclassified / NoData pixels excluded from category shares: ${unclassifiedInfo.area_km2} km² (${unclassifiedInfo.percent_of_polygon}% of polygon).`
              : ""}
          </p>
          <div className="table-wrap">
            <table className="compare-table">
              <thead>
                <tr>
                  <th>Category</th>
                  <th>{baseYear} Baseline</th>
                  <th>{baseYear} Share</th>
                  <th>{year} Simulated</th>
                  <th>{year} Share</th>
                </tr>
              </thead>
              <tbody>
                {predictedCats.map((cat) => {
                  const base = baselineCats.find((b) => b.key === cat.key);
                  return (
                    <tr key={cat.key}>
                      <td>
                        <span className="swatch" style={{ backgroundColor: cat.color, marginRight: 8 }} />
                        <strong>{cat.label}</strong>
                      </td>
                      <td className="tabular-nums">{base?.area_km2 ?? 0} km²</td>
                      <td className="tabular-nums">{base?.percent ?? 0}%</td>
                      <td className="tabular-nums">{cat.area_km2} km²</td>
                      <td className="tabular-nums">{cat.percent}%</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <div className="chart-box">
            <PlotlyChart
              theme={theme}
              data={[
                {
                  type: "bar",
                  name: `${baseYear} Baseline`,
                  x: baselineCats.map((c) => c.label),
                  y: baselineCats.map((c) => c.area_km2),
                  marker: { color: "#64748b" },
                },
                {
                  type: "bar",
                  name: `Simulated ${year}`,
                  x: predictedCats.map((c) => c.label),
                  y: predictedCats.map((c) => c.area_km2),
                  marker: { color: "#06b6d4" },
                },
              ]}
              layout={{
                barmode: "group",
                title: { text: `Land-Use Summary (${baseYear} vs ${year})`, font: { size: 14 } },
                yaxis: { title: "Area (km²)" },
                legend: { orientation: "h", y: -0.22 },
              }}
            />
          </div>
        </AccordionSection>

        <AccordionSection
          id="expansion"
          title="2. Urban Expansion Statistics"
          icon={TrendingUp}
          openId={openSection}
          onToggle={setOpenSection}
        >
          <div className="kpi-grid-4">
            <div className="kpi-tile">
              <span>Built-up ({baseYear})</span>
              <strong>{urban_expansion.existing_built_up_km2} km²</strong>
            </div>
            <div className="kpi-tile">
              <span>Simulated ({year})</span>
              <strong>{urban_expansion.future_built_up_km2} km²</strong>
            </div>
            <div className="kpi-tile">
              <span>Newly Developed</span>
              <strong>+{urban_expansion.newly_developed_km2} km²</strong>
            </div>
            <div className="kpi-tile">
              <span>Percent Increase</span>
              <strong>+{urban_expansion.percentage_increase}%</strong>
            </div>
          </div>
          {urban_expansion.capped_by_land_supply && (
            <p className="muted-sm" style={{ marginTop: 10 }}>
              Note: Expansion at {year} reached the maximum developable land capacity inside the polygon.
            </p>
          )}
          <div className="chart-box">
            <PlotlyChart
              theme={theme}
              data={[
                {
                  type: "bar",
                  x: [`Baseline (${baseYear})`, "Newly Developed", `Total Built-up (${year})`],
                  y: [
                    urban_expansion.existing_built_up_km2,
                    urban_expansion.newly_developed_km2,
                    urban_expansion.future_built_up_km2,
                  ],
                  marker: { color: ["#14b8a6", "#f97316", "#3b82f6"] },
                },
              ]}
              layout={{
                title: { text: `Urban Expansion by ${year} (km²)`, font: { size: 14 } },
                yaxis: { title: "Area (km²)" },
              }}
            />
          </div>
        </AccordionSection>

        <AccordionSection
          id="changes"
          title="3. Land-Use Conversions"
          icon={Layers}
          openId={openSection}
          onToggle={setOpenSection}
        >
          <div className="kpi-grid-3">
            <div className="kpi-tile">
              <span>Agriculture → Built-up</span>
              <strong>{landuse_changes.agriculture_to_built_up_km2} km²</strong>
            </div>
            <div className="kpi-tile">
              <span>Vegetation → Built-up</span>
              <strong>{landuse_changes.vegetation_to_built_up_km2} km²</strong>
            </div>
            <div className="kpi-tile">
              <span>Other Land → Built-up</span>
              <strong>{landuse_changes.other_to_built_up_km2} km²</strong>
            </div>
          </div>

          {landuse_changes.transitions.length > 0 ? (
            <div className="chart-box">
              <PlotlyChart
                theme={theme}
                data={[
                  {
                    type: "bar",
                    x: landuse_changes.transitions.map((t) => `${t.from_class} → Built-up`),
                    y: landuse_changes.transitions.map((t) => t.area_km2),
                    marker: { color: landuse_changes.transitions.map((t) => t.color) },
                    text: landuse_changes.transitions.map((t) => `${t.share_of_new_growth_pct}%`),
                    textposition: "outside",
                    cliponaxis: false,
                  },
                ]}
                layout={{
                  margin: { t: 58, r: 18, b: 64, l: 56 },
                  title: { text: `Land-Cover Conversions by ${year} (km²)`, font: { size: 14 } },
                  yaxis: { title: "Converted Area (km²)", automargin: true },
                }}
              />
            </div>
          ) : (
            <p className="muted-sm" style={{ marginTop: 10 }}>
              No simulated land-cover conversions for this configuration.
            </p>
          )}
        </AccordionSection>

        <AccordionSection
          id="environment"
          title="4. Environmental Impact"
          icon={Leaf}
          openId={openSection}
          onToggle={setOpenSection}
        >
          <div className="kpi-grid-4">
            <div className="kpi-tile">
              <span>Vegetation Change</span>
              <strong>{environmental_impact.vegetation_change_km2} km²</strong>
              <small>{environmental_impact.vegetation_change_pct}% vs {baseYear}</small>
            </div>
            <div className="kpi-tile">
              <span>Agricultural Change</span>
              <strong>{environmental_impact.agriculture_change_km2} km²</strong>
              <small>{environmental_impact.agriculture_change_pct}% vs {baseYear}</small>
            </div>
            <div className="kpi-tile">
              <span>Water Bodies</span>
              <strong>{environmental_impact.water_area_km2} km²</strong>
              <small>{environmental_impact.water_change_pct}% change (Protected)</small>
            </div>
            <div className="kpi-tile">
              <span>Restricted Preserved</span>
              <strong>{environmental_impact.restricted_areas_preserved_km2} km²</strong>
              <small>
                Water buffer: {environmental_impact.water_and_buffer_km2} km² • Steep:{" "}
                {environmental_impact.steep_terrain_km2} km²
              </small>
            </div>
          </div>
        </AccordionSection>

        <AccordionSection
          id="suitability"
          title="5. Development Suitability"
          icon={MapPin}
          openId={openSection}
          onToggle={setOpenSection}
        >
          <div className="card-head-row wrap-gap" style={{ marginBottom: 12 }}>
            <p className="muted-sm">
              Developable land inside polygon:{" "}
              <strong>{suitability.developable_area_km2} km²</strong> • Mean suitability:{" "}
              <strong>{suitability.mean_suitability}</strong>
            </p>
            {onSelectSuitabilityMap && (
              <MotionButton variant="secondary" size="sm" onClick={onSelectSuitabilityMap}>
                Show Suitability Layer on Map
              </MotionButton>
            )}
          </div>
          <div className="kpi-grid-3">
            <div className="kpi-tile">
              <span>High Suitability (≥0.65)</span>
              <strong>{suitability.suitability_bands_km2.high_suitability} km²</strong>
            </div>
            <div className="kpi-tile">
              <span>Moderate (0.40–0.65)</span>
              <strong>{suitability.suitability_bands_km2.moderate_suitability} km²</strong>
            </div>
            <div className="kpi-tile">
              <span>Low (&lt;0.40)</span>
              <strong>{suitability.suitability_bands_km2.low_suitability} km²</strong>
            </div>
          </div>
          <div className="chart-box">
            <PlotlyChart
              theme={theme}
              data={[
                {
                  type: "bar",
                  x: suitability.histogram.bins,
                  y: suitability.histogram.area_km2,
                  marker: { color: "#06b6d4" },
                },
              ]}
              layout={{
                title: { text: "Suitability Score Distribution Inside Polygon", font: { size: 14 } },
                xaxis: { title: "Suitability Score Bin" },
                yaxis: { title: "Area (km²)" },
              }}
            />
          </div>
        </AccordionSection>

        <AccordionSection
          id="methodology"
          title="6. Methodology, Sources & Quality"
          icon={ShieldCheck}
          openId={openSection}
          onToggle={setOpenSection}
        >
          <ul className="method-list">
            <li>
              <strong>Selected Area:</strong> {prediction_details.selected_location} (
              {prediction_details.polygon_area_km2} km², {prediction_details.utm_zone_label}, EPSG:
              {prediction_details.utm_epsg})
            </li>
            <li>
              <strong>Baseline Reference:</strong> {baseYear} ({baseline_source}) • Valid coverage:{" "}
              {bQual.valid_coverage_pct ?? 100}% • Missing/cloud: {bQual.missing_pixels_pct ?? 0}%
              {bQual.observation_dates?.length
                ? ` • Observation dates: ${bQual.observation_dates.join(", ")}`
                : ""}
            </li>
            <li>
              <strong>Forecast Horizon:</strong> +{horizon_years} years relative to verified{" "}
              {baseYear} baseline ({year})
            </li>
            <li>
              <strong>Data Sources:</strong> {prediction_details.data_sources.join(" • ")}
            </li>
            {is_simulated && (
              <li>
                <strong>Simulation Assumptions:</strong>{" "}
                {prediction_details.assumptions.growth_profile} (
                {prediction_details.assumptions.assumed_annual_growth_rate_pct}%/yr assumed, cumulative
                target +{prediction_details.assumptions.cumulative_expansion_target_pct}%, water buffer{" "}
                {prediction_details.assumptions.water_buffer_m} m, max slope{" "}
                {prediction_details.assumptions.max_slope_deg}°)
              </li>
            )}
          </ul>
          <strong className="method-subhead">Limitations &amp; Scientific Notes</strong>
          <ul className="method-list">
            {prediction_details.limitations.map((lim, i) => (
              <li key={i}>{lim}</li>
            ))}
          </ul>
        </AccordionSection>
      </section>
    </motion.div>
  );
}
