import { useMemo, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  Activity,
  BarChart3,
  ChevronDown,
  Clock,
  Download,
  Filter,
  GitCompareArrows,
  Layers,
  Leaf,
  MapPin,
  PieChart,
  Play,
  ShieldCheck,
  TrendingUp,
} from "lucide-react";
import PlotlyChart from "../components/PlotlyChart.jsx";
import { FUTURE_TARGET_YEARS } from "../components/PredictionControls.jsx";
import AnimatedNumber from "../components/ui/AnimatedNumber.jsx";
import { MotionButton, MotionCard, PAGE_EASE } from "../components/ui/MotionPrimitives.jsx";

function csvCell(val) {
  const s = String(val ?? "");
  if (s.includes(",") || s.includes('"') || s.includes("\n")) {
    return `"${s.replaceAll('"', '""')}"`;
  }
  return s;
}

function CollapsibleAnalyticsSection({
  id,
  stepNum,
  title,
  subtitle,
  icon: Icon,
  isOpen,
  onToggle,
  rightBadge,
  children,
}) {
  return (
    <section className="analytics-section-card">
      <button
        type="button"
        className={`accordion-trigger ${isOpen ? "open" : ""}`}
        onClick={() => onToggle(id)}
        aria-expanded={isOpen}
      >
        <div className="analytics-sec-head">
          <span className="analytics-step-num">{stepNum}</span>
          {Icon && <Icon size={17} className="accent-cyan shrink-0" />}
          <div style={{ textAlign: "left" }}>
            <div style={{ fontWeight: 700, fontSize: "0.95rem" }}>{title}</div>
            {subtitle && (
              <div className="muted-sm" style={{ fontSize: "0.76rem", fontWeight: 400 }}>
                {subtitle}
              </div>
            )}
          </div>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          {rightBadge}
          <ChevronDown
            size={17}
            style={{
              transform: isOpen ? "rotate(180deg)" : "rotate(0deg)",
              transition: "transform 0.2s ease",
            }}
          />
        </div>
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
    </section>
  );
}

export default function AnalyticsInsightsView({
  confirmedAoi,
  prediction,
  historicalData,
  baselineAssessment,
  selectedYear,
  onChangeSelectedYear,
  onRunSimulationForYear,
  onRunHistoricalAnalysis,
  onNavigate,
  onOpenSuitabilityOnMap,
  onToast,
  activeJob,
  submittingJob,
  theme = "dark",
}) {
  const [unitMode, setUnitMode] = useState("km2"); // "km2" | "pct"
  const [donutEpoch, setDonutEpoch] = useState("future"); // "baseline" | "future"
  const [selectedCategory, setSelectedCategory] = useState("all");
  const [transitionFilter, setTransitionFilter] = useState("all"); // "all" | "changed" | "persistent"
  const [historicalBusy, setHistoricalBusy] = useState(false);

  const [openSections, setOpenSections] = useState({
    distribution: true,
    comparison: true,
    historical: true,
    transitions: true,
    environmental: true,
    suitability: true,
    quality: false,
  });

  function toggleSection(id) {
    setOpenSections((prev) => ({ ...prev, [id]: !prev[id] }));
  }

  function setAllSections(openVal) {
    setOpenSections({
      distribution: openVal,
      comparison: openVal,
      historical: openVal,
      transitions: openVal,
      environmental: openVal,
      suitability: openVal,
      quality: openVal,
    });
  }

  const pred = prediction;
  const baseYear = pred?.baseline_year || pred?.prediction_details?.baseline_year || 2026;
  const targetYear = pred?.year || selectedYear;
  const baseCats = useMemo(
    () => pred?.landuse_summary?.baseline || pred?.landuse_summary?.baseline_2021 || [],
    [pred]
  );
  const predCats = useMemo(() => pred?.landuse_summary?.predicted || [], [pred]);

  const filteredBaseCats = useMemo(
    () => (selectedCategory === "all" ? baseCats : baseCats.filter((c) => c.key === selectedCategory)),
    [baseCats, selectedCategory]
  );
  const filteredPredCats = useMemo(
    () => (selectedCategory === "all" ? predCats : predCats.filter((c) => c.key === selectedCategory)),
    [predCats, selectedCategory]
  );

  // Derived Transition Matrix data (real pixel cross-tabulation from backend)
  const tm = pred?.landuse_changes?.transition_matrix || null;
  const filteredTmRows = useMemo(() => {
    const rows = tm?.rows || [];
    return rows.filter((row) => {
      if (transitionFilter === "changed" && row.is_persistent) return false;
      if (transitionFilter === "persistent" && !row.is_persistent) return false;
      if (
        selectedCategory !== "all" &&
        row.from_key !== selectedCategory &&
        row.to_key !== selectedCategory
      ) {
        return false;
      }
      return true;
    });
  }, [tm, transitionFilter, selectedCategory]);

  // Historical Timeline + Simulated point series (never connects missing epochs artificially)
  const timelineChartData = useMemo(() => {
    const pts = (historicalData?.timeline || []).slice().sort((a, b) => a.year - b.year);
    if (!pts.length && !pred) return null;

    const obsYears = pts.map((t) => t.year);
    const obsBuilt = pts.map((t) => (unitMode === "pct" ? t.built_up_pct : t.built_up_km2));
    const obsHover = pts.map(
      (t) =>
        `<b>Observed ${t.year}</b><br>` +
        `Built-up: ${t.built_up_km2} km² (${t.built_up_pct}%)<br>` +
        `Source: ${t.source}<br>` +
        `Dates: ${(t.observation_dates || []).join(", ") || "N/A"}`
    );

    const traces = [];
    if (obsYears.length > 0) {
      traces.push({
        type: "scatter",
        mode: "lines+markers",
        name: "Observed Historical Built-up",
        x: obsYears,
        y: obsBuilt,
        text: obsHover,
        hoverinfo: "text",
        line: { color: "#06b6d4", width: 3 },
        marker: { size: 9, color: "#22d3ee", line: { color: "#0f172a", width: 1.5 } },
      });
    }

    if (pred && pred.is_simulated) {
      const anchorVal =
        unitMode === "pct"
          ? pred.landuse_summary?.baseline_by_key?.built_up?.percent ?? 0
          : pred.urban_expansion?.existing_built_up_km2 ?? 0;
      const futureVal =
        unitMode === "pct"
          ? pred.urban_expansion?.future_urban_share_pct ?? 0
          : pred.urban_expansion?.future_built_up_km2 ?? 0;

      traces.push({
        type: "scatter",
        mode: "lines+markers",
        name: `Simulated Scenario (${baseYear} → ${targetYear})`,
        x: [baseYear, targetYear],
        y: [anchorVal, futureVal],
        text: [
          `<b>Baseline Anchor (${baseYear})</b><br>Built-up: ${pred.urban_expansion?.existing_built_up_km2} km²`,
          `<b>Simulated Scenario (${targetYear})</b><br>` +
            `Projected Built-up: ${pred.urban_expansion?.future_built_up_km2} km² (${pred.urban_expansion?.future_urban_share_pct}%)<br>` +
            `Added: +${pred.urban_expansion?.newly_developed_km2} km² (+${pred.urban_expansion?.percentage_increase}%)<br>` +
            `Scenario-based GIS projection (not observed fact)`,
        ],
        hoverinfo: "text",
        line: { color: "#f59e0b", width: 3, dash: "dash" },
        marker: {
          size: 11,
          symbol: "diamond",
          color: "#f59e0b",
          line: { color: "#0f172a", width: 1.5 },
        },
      });
    }

    return { traces, pts };
  }, [historicalData, pred, unitMode, baseYear, targetYear]);

  async function handleFetchHistoryClick() {
    if (!onRunHistoricalAnalysis) return;
    try {
      setHistoricalBusy(true);
      await onRunHistoricalAnalysis();
    } finally {
      setHistoricalBusy(false);
    }
  }

  function handleExportCsv() {
    if (!pred) return;
    const lines = [];
    const pushRow = (arr) => lines.push(arr.map(csvCell).join(","));

    pushRow(["Landora Ai – Urban Growth & Land-Use Analytics Export"]);
    pushRow(["Location", pred.aoi.name]);
    pushRow(["AOI ID", pred.aoi.aoi_id]);
    pushRow(["Total Polygon Area (km2)", pred.prediction_details.polygon_area_km2]);
    pushRow(["Valid Classified Area (km2)", pred.landuse_summary.valid_classified_area_km2]);
    pushRow(["Projected CRS", `EPSG:${pred.aoi.utm_epsg}`]);
    pushRow(["Baseline Year", baseYear]);
    pushRow(["Baseline Source", pred.baseline_source]);
    pushRow(["Target Year (Simulated)", targetYear]);
    pushRow(["Growth Profile", pred.prediction_details.assumptions?.growth_profile]);
    pushRow([]);

    pushRow(["LAND-USE DISTRIBUTION COMPARISON"]);
    pushRow(["Category", `${baseYear} Baseline (km2)`, `${baseYear} Share (%)`, `${targetYear} Simulated (km2)`, `${targetYear} Share (%)`, "Delta (km2)"]);
    for (const pc of predCats) {
      const bc = baseCats.find((b) => b.key === pc.key);
      const bKm2 = bc?.area_km2 ?? 0;
      pushRow([pc.label, bKm2, bc?.percent ?? 0, pc.area_km2, pc.percent, (pc.area_km2 - bKm2).toFixed(4)]);
    }
    pushRow([]);

    pushRow(["URBAN EXPANSION & ENVIRONMENTAL IMPACT"]);
    pushRow(["Existing Built-up (km2)", pred.urban_expansion.existing_built_up_km2]);
    pushRow(["Simulated Built-up (km2)", pred.urban_expansion.future_built_up_km2]);
    pushRow(["Newly Allocated Built-up (km2)", pred.urban_expansion.newly_developed_km2]);
    pushRow(["Built-up Increase (%)", pred.urban_expansion.percentage_increase]);
    pushRow(["Forest Change (km2)", pred.environmental_impact.forest_change_km2 ?? ""]);
    pushRow(["Vegetation Change (km2)", pred.environmental_impact.vegetation_change_km2]);
    pushRow(["Agriculture Change (km2)", pred.environmental_impact.agriculture_change_km2]);
    pushRow(["Water Area (km2)", pred.environmental_impact.water_area_km2]);
    pushRow(["Restricted Areas Preserved (km2)", pred.environmental_impact.restricted_areas_preserved_km2]);
    pushRow([]);

    if (tm?.rows?.length) {
      pushRow([`LAND-USE TRANSITION MATRIX (${baseYear} -> ${targetYear})`]);
      pushRow(["From Category", "To Category", "Status", "Area (km2)", "Share of Valid Area (%)"]);
      for (const r of tm.rows) {
        pushRow([r.from_label, r.to_label, r.is_persistent ? "Unchanged" : "Converted", r.area_km2, r.percent_of_valid]);
      }
      pushRow([]);
    }

    if (historicalData?.timeline?.length) {
      pushRow(["HISTORICAL OBSERVATIONS (ACTUAL SATELLITE ARCHIVES)"]);
      pushRow(["Year", "Source", "Resolution (m)", "Built-up (km2)", "Built-up (%)", "Observation Dates"]);
      for (const h of historicalData.timeline) {
        pushRow([h.year, h.source, h.resolution_m, h.built_up_km2, h.built_up_pct, (h.observation_dates || []).join(" | ")]);
      }
      pushRow([]);
    }

    const suit = pred.suitability;
    if (suit) {
      pushRow(["DEVELOPMENT SUITABILITY BREAKDOWN"]);
      pushRow(["Developable Area (km2)", suit.developable_area_km2]);
      pushRow(["High Suitability >=0.65 (km2)", suit.suitability_bands_km2?.high_suitability ?? 0]);
      pushRow(["Moderate Suitability 0.40-0.65 (km2)", suit.suitability_bands_km2?.moderate_suitability ?? 0]);
      pushRow(["Low Suitability <0.40 (km2)", suit.suitability_bands_km2?.low_suitability ?? 0]);
      pushRow(["Excluded Water & Buffer (km2)", suit.excluded_breakdown_km2?.water_and_buffer ?? 0]);
      pushRow(["Excluded Protected Areas (km2)", suit.excluded_breakdown_km2?.protected_areas ?? 0]);
      pushRow(["Excluded Steep Terrain (km2)", suit.excluded_breakdown_km2?.steep_terrain ?? 0]);
      pushRow(["Excluded Existing Urban (km2)", suit.excluded_breakdown_km2?.existing_urban ?? 0]);
    }

    const blob = new Blob([lines.join("\n")], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `landora-ai-analytics-${pred.aoi.aoi_id}-${targetYear}.csv`;
    a.click();
    URL.revokeObjectURL(url);
    onToast?.("success", `Exported verified CSV dataset for ${pred.aoi.name} (${targetYear}).`);
  }

  if (!confirmedAoi) {
    return (
      <MotionCard className="empty-state-card">
        <BarChart3 size={34} className="accent-cyan" />
        <h3>Confirm a Study Polygon to Unlock Analytics &amp; Insights</h3>
        <p className="muted-sm">
          Analytics charts, transition matrices, and environmental summaries are computed strictly from real
          raster and vector GIS calculations inside your confirmed polygon boundary.
        </p>
        <MotionButton variant="primary" onClick={() => onNavigate("map")}>
          Open Satellite Map &amp; Draw Polygon
        </MotionButton>
      </MotionCard>
    );
  }

  if (!pred) {
    return (
      <MotionCard className="empty-state-card">
        <BarChart3 size={34} className="accent-cyan" />
        <h3>Run a Simulation for {confirmedAoi.name}</h3>
        <p className="muted-sm">
          Your {confirmedAoi.area_km2} km² polygon (EPSG:{confirmedAoi.utm_epsg}) is confirmed. Select a
          future target year and launch the GIS simulation to populate all interactive analytics charts.
        </p>
        <div style={{ display: "flex", gap: 10, flexWrap: "wrap", justifyContent: "center" }}>
          <select
            className="select-input"
            value={selectedYear}
            onChange={(e) => onChangeSelectedYear?.(Number(e.target.value))}
            style={{ width: 170 }}
          >
            {FUTURE_TARGET_YEARS.map((y) => (
              <option key={y} value={y}>
                Target {y} (Simulated)
              </option>
            ))}
          </select>
          <MotionButton
            variant="accent"
            disabled={submittingJob || Boolean(activeJob?.is_active)}
            onClick={() => onRunSimulationForYear?.(selectedYear)}
          >
            <Play size={15} />
            Run Urban Growth Simulation
          </MotionButton>
          <MotionButton variant="secondary" onClick={() => onNavigate("simulation")}>
            Open Simulation Workspace
          </MotionButton>
        </div>
      </MotionCard>
    );
  }

  const ue = pred.urban_expansion;
  const env = pred.environmental_impact;
  const suit = pred.suitability;
  const bQual = pred.baseline_quality || baselineAssessment?.baseline_quality || {};
  const unclassifiedInfo = pred.landuse_summary?.unclassified || {};
  const forestDelta =
    env.forest_change_km2 !== undefined
      ? env.forest_change_km2
      : Number(
          (
            (pred.landuse_summary?.predicted_by_key?.forest?.area_km2 ?? 0) -
            (pred.landuse_summary?.baseline_by_key?.forest?.area_km2 ?? 0)
          ).toFixed(4)
        );
  const forestBaseKm2 =
    env.forest_baseline_km2 ?? pred.landuse_summary?.baseline_by_key?.forest?.area_km2 ?? 0;
  const forestPredKm2 =
    env.forest_predicted_km2 ?? pred.landuse_summary?.predicted_by_key?.forest?.area_km2 ?? 0;
  const forestPct =
    env.forest_change_pct !== undefined
      ? env.forest_change_pct
      : forestBaseKm2 > 0
      ? Number(((forestDelta / forestBaseKm2) * 100).toFixed(2))
      : 0;

  const activeDonutList = donutEpoch === "baseline" ? filteredBaseCats : filteredPredCats;
  const donutPositive = activeDonutList.filter((c) => c.area_km2 > 0);

  const suitTotalExcluded = Number(
    (
      (suit?.excluded_breakdown_km2?.existing_urban ?? 0) +
      (suit?.excluded_breakdown_km2?.water_and_buffer ?? 0) +
      (suit?.excluded_breakdown_km2?.protected_areas ?? 0) +
      (suit?.excluded_breakdown_km2?.steep_terrain ?? 0) +
      (suit?.excluded_breakdown_km2?.nodata_open_sea ?? 0)
    ).toFixed(4)
  );

  return (
    <div className="view-stack">
      {/* Analytics Filter & Export Toolbar */}
      <MotionCard hover={false}>
        <div className="card-head-row wrap-gap">
          <div>
            <div className="title-with-icon">
              <BarChart3 size={19} className="accent-cyan" />
              <h3>Analytics &amp; Insights — {pred.aoi.name}</h3>
            </div>
            <p className="muted-sm">
              Strictly computed from {bQual.resolution_m ?? 10} m clipped UTM raster cells •{" "}
              {pred.baseline_source} ({baseYear} Observed) vs {targetYear} Scenario
            </p>
          </div>

          <div className="analytics-toolbar-controls">
            <div className="segmented-pills" role="group" aria-label="Chart Value Units">
              <button
                type="button"
                className={`seg-btn ${unitMode === "km2" ? "active" : ""}`}
                onClick={() => setUnitMode("km2")}
              >
                Area (km²)
              </button>
              <button
                type="button"
                className={`seg-btn ${unitMode === "pct" ? "active" : ""}`}
                onClick={() => setUnitMode("pct")}
              >
                Share (%)
              </button>
            </div>

            <div className="inline-year-switch">
              <select
                className="select-input select-sm"
                aria-label="Compare Target Year"
                value={selectedYear}
                onChange={(e) => {
                  const yr = Number(e.target.value);
                  onChangeSelectedYear?.(yr);
                  onRunSimulationForYear?.(yr);
                }}
                disabled={submittingJob || Boolean(activeJob?.is_active)}
              >
                {FUTURE_TARGET_YEARS.map((y) => (
                  <option key={y} value={y}>
                    Compare {y} (Sim)
                  </option>
                ))}
              </select>
            </div>

            <MotionButton variant="secondary" size="sm" onClick={() => setAllSections(true)}>
              Expand All
            </MotionButton>
            <MotionButton variant="secondary" size="sm" onClick={() => setAllSections(false)}>
              Collapse
            </MotionButton>
            <MotionButton variant="primary" size="sm" onClick={handleExportCsv}>
              <Download size={14} />
              Export CSV
            </MotionButton>
          </div>
        </div>

        {/* Category Filter Chips */}
        <div className="category-filter-row">
          <span className="filter-label">
            <Filter size={13} />
            Filter Category:
          </span>
          <button
            type="button"
            className={`cat-chip ${selectedCategory === "all" ? "active" : ""}`}
            onClick={() => setSelectedCategory("all")}
          >
            All Categories
          </button>
          {predCats.map((cat) => (
            <button
              key={cat.key}
              type="button"
              className={`cat-chip ${selectedCategory === cat.key ? "active" : ""}`}
              onClick={() =>
                setSelectedCategory((prev) => (prev === cat.key ? "all" : cat.key))
              }
            >
              <span className="swatch" style={{ backgroundColor: cat.color }} />
              {cat.label}
            </button>
          ))}
        </div>
      </MotionCard>

      {/* Section 1 (Requirement 7): Overview KPI Cards */}
      <div className="analytics-kpi-grid">
        <div className="kpi-tile">
          <span>Total Selected Area</span>
          <strong>
            <AnimatedNumber value={pred.prediction_details.polygon_area_km2} decimals={2} suffix=" km²" />
          </strong>
          <small>
            Valid raster: {pred.landuse_summary.valid_classified_area_km2} km² • EPSG:{pred.aoi.utm_epsg}
          </small>
        </div>

        <div className="kpi-tile">
          <span>Existing Built-up ({baseYear})</span>
          <strong>
            <AnimatedNumber value={ue.existing_built_up_km2} decimals={3} suffix=" km²" />
          </strong>
          <small>
            {pred.landuse_summary?.baseline_by_key?.built_up?.percent ?? 0}% of valid land (Observed)
          </small>
        </div>

        <div className="kpi-tile">
          <span>
            Simulated Built-up ({targetYear}) <em className="sim-badge">Simulated</em>
          </span>
          <strong className="accent-cyan">
            <AnimatedNumber value={ue.future_built_up_km2} decimals={3} suffix=" km²" />
          </strong>
          <small>{ue.future_urban_share_pct}% projected urban share</small>
        </div>

        <div className="kpi-tile">
          <span>
            Newly Allocated Urban <em className="sim-badge">Simulated</em>
          </span>
          <strong>
            +<AnimatedNumber value={ue.newly_developed_km2} decimals={3} suffix=" km²" />
          </strong>
          <small>
            +{ue.percentage_increase}% increase vs {baseYear} baseline
          </small>
        </div>

        <div className="kpi-tile">
          <span>Forest / Vegetation Change</span>
          <strong style={{ color: env.vegetation_change_km2 < 0 ? "#fb923c" : "var(--accent-teal)" }}>
            {env.vegetation_change_km2 >= 0 ? "+" : ""}
            <AnimatedNumber value={env.vegetation_change_km2} decimals={3} suffix=" km²" />
          </strong>
          <small>
            Forest: {forestDelta >= 0 ? `+${forestDelta}` : forestDelta} km² ({forestPct}%) • Veg:{" "}
            {env.vegetation_change_pct}%
          </small>
        </div>

        <div className="kpi-tile">
          <span>Agricultural Land Change</span>
          <strong style={{ color: env.agriculture_change_km2 < 0 ? "#fbbf24" : "var(--accent-teal)" }}>
            {env.agriculture_change_km2 >= 0 ? "+" : ""}
            <AnimatedNumber value={env.agriculture_change_km2} decimals={3} suffix=" km²" />
          </strong>
          <small>
            {env.agriculture_baseline_km2} → {env.agriculture_predicted_km2} km² ({env.agriculture_change_pct}%)
          </small>
        </div>
      </div>

      {/* Collapsible Dashboard Sections 2 through 8 */}
      <CollapsibleAnalyticsSection
        id="distribution"
        stepNum="2"
        title="Land-Use Distribution"
        subtitle={`Proportional composition across Built-up, Agriculture, Forest, Shrubland, Grassland, Water & Bare`}
        icon={PieChart}
        isOpen={openSections.distribution}
        onToggle={toggleSection}
        rightBadge={
          <span className="pill-tag pill-teal">
            Valid: {pred.landuse_summary.valid_classified_area_km2} km²
          </span>
        }
      >
        <div className="card-head-row wrap-gap" style={{ marginBottom: 10 }}>
          <div className="segmented-pills">
            <button
              type="button"
              className={`seg-btn ${donutEpoch === "baseline" ? "active" : ""}`}
              onClick={() => setDonutEpoch("baseline")}
            >
              {baseYear} Baseline (Observed)
            </button>
            <button
              type="button"
              className={`seg-btn ${donutEpoch === "future" ? "active" : ""}`}
              onClick={() => setDonutEpoch("future")}
            >
              {targetYear} Future (Simulated)
            </button>
          </div>
          {unclassifiedInfo.area_km2 > 0 && (
            <span className="muted-sm">
              NoData excluded from shares: {unclassifiedInfo.area_km2} km² ({unclassifiedInfo.percent_of_polygon}%)
            </span>
          )}
        </div>

        <div className="two-col-analytics">
          <div className="chart-box" style={{ marginTop: 0 }}>
            <PlotlyChart
              theme={theme}
              height={340}
              showDownloadPng={true}
              exportFilename={`landora-ai-distribution-${pred.aoi.aoi_id}-${donutEpoch}`}
              data={[
                {
                  type: "pie",
                  hole: 0.56,
                  labels: donutPositive.map((c) => c.label),
                  values: donutPositive.map((c) => (unitMode === "pct" ? c.percent : c.area_km2)),
                  marker: {
                    colors: donutPositive.map((c) => c.color),
                    line: { color: theme === "dark" ? "#0b1220" : "#ffffff", width: 2 },
                  },
                  textinfo: "label+percent",
                  hovertemplate: donutPositive.map(
                    (c) =>
                      `<b>${c.label}</b><br>Area: ${c.area_km2} km²<br>Valid Share: ${c.percent}%<extra></extra>`
                  ),
                },
              ]}
              layout={{
                margin: { t: 42, r: 14, b: 18, l: 14 },
                title: {
                  text:
                    donutEpoch === "baseline"
                      ? `Observed ${baseYear} Land-Use Mix`
                      : `Simulated ${targetYear} Land-Use Mix`,
                  font: { size: 14 },
                },
                legend: { orientation: "h", y: -0.06 },
              }}
            />
          </div>

          <div className="table-wrap">
            <table className="compare-table">
              <thead>
                <tr>
                  <th>Category</th>
                  <th>Area (km²)</th>
                  <th>Share (%)</th>
                </tr>
              </thead>
              <tbody>
                {activeDonutList.map((c) => (
                  <tr key={c.key}>
                    <td>
                      <span className="swatch" style={{ backgroundColor: c.color, marginRight: 8 }} />
                      <strong>{c.label}</strong>
                    </td>
                    <td className="tabular-nums">{c.area_km2} km²</td>
                    <td className="tabular-nums">{c.percent}%</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </CollapsibleAnalyticsSection>

      <CollapsibleAnalyticsSection
        id="comparison"
        stepNum="3"
        title="Baseline vs Future Comparison"
        subtitle={`Side-by-side comparison of Observed ${baseYear} vs Simulated ${targetYear} (${unitMode === "pct" ? "%" : "km²"})`}
        icon={GitCompareArrows}
        isOpen={openSections.comparison}
        onToggle={toggleSection}
        rightBadge={<span className="pill-tag pill-amber">Simulated +{pred.horizon_years} yrs</span>}
      >
        <div className="chart-box" style={{ marginTop: 0 }}>
          <PlotlyChart
            theme={theme}
            height={330}
            showDownloadPng={true}
            exportFilename={`landora-ai-baseline-vs-${targetYear}-${pred.aoi.aoi_id}`}
            data={[
              {
                type: "bar",
                name: `${baseYear} Observed Baseline`,
                x: filteredBaseCats.map((c) => c.label),
                y: filteredBaseCats.map((c) => (unitMode === "pct" ? c.percent : c.area_km2)),
                marker: { color: "#64748b" },
                hovertemplate: "%{x}: %{y} " + (unitMode === "pct" ? "%" : "km²") + "<extra>Observed</extra>",
              },
              {
                type: "bar",
                name: `${targetYear} Simulated Scenario`,
                x: filteredPredCats.map((c) => c.label),
                y: filteredPredCats.map((c) => (unitMode === "pct" ? c.percent : c.area_km2)),
                marker: { color: "#06b6d4" },
                hovertemplate: "%{x}: %{y} " + (unitMode === "pct" ? "%" : "km²") + "<extra>Simulated</extra>",
              },
            ]}
            layout={{
              barmode: "group",
              title: {
                text: `Land-Use Area: ${baseYear} Baseline vs ${targetYear} Simulated`,
                font: { size: 14 },
              },
              yaxis: { title: unitMode === "pct" ? "Valid Share (%)" : "Area (km²)" },
              legend: { orientation: "h", y: -0.2 },
            }}
          />
        </div>

        <div className="table-wrap" style={{ marginTop: 12 }}>
          <table className="compare-table">
            <thead>
              <tr>
                <th>Land Category</th>
                <th>{baseYear} Baseline</th>
                <th>{targetYear} Simulated</th>
                <th>Net Delta (km²)</th>
                <th>Share Delta (pp)</th>
              </tr>
            </thead>
            <tbody>
              {filteredPredCats.map((pc) => {
                const bc = filteredBaseCats.find((b) => b.key === pc.key);
                const bKm2 = bc?.area_km2 ?? 0;
                const bPct = bc?.percent ?? 0;
                const dKm2 = Number((pc.area_km2 - bKm2).toFixed(4));
                const dPct = Number((pc.percent - bPct).toFixed(2));
                return (
                  <tr key={pc.key}>
                    <td>
                      <span className="swatch" style={{ backgroundColor: pc.color, marginRight: 8 }} />
                      <strong>{pc.label}</strong>
                    </td>
                    <td className="tabular-nums">
                      {bKm2} km² ({bPct}%)
                    </td>
                    <td className="tabular-nums">
                      {pc.area_km2} km² ({pc.percent}%)
                    </td>
                    <td
                      className="tabular-nums"
                      style={{
                        color: dKm2 > 0 ? "#22d3ee" : dKm2 < 0 ? "#fb923c" : "inherit",
                        fontWeight: 600,
                      }}
                    >
                      {dKm2 > 0 ? `+${dKm2}` : dKm2} km²
                    </td>
                    <td className="tabular-nums">{dPct > 0 ? `+${dPct}` : dPct} pp</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </CollapsibleAnalyticsSection>

      <CollapsibleAnalyticsSection
        id="historical"
        stepNum="4"
        title="Historical Development Timeline (2016–2026 Observed + Simulated Horizon)"
        subtitle="Plots only verified historical satellite epochs — missing years are never interpolated"
        icon={Clock}
        isOpen={openSections.historical}
        onToggle={toggleSection}
        rightBadge={
          <span className="pill-tag pill-cyan">
            {historicalData?.timeline?.length || 0} Observed Epochs
          </span>
        }
      >
        {!historicalData || !historicalData.timeline?.length ? (
          <div className="empty-inline-box">
            <p className="muted-sm">
              Historical observations (2016–2026) have not been loaded for this polygon yet. Fetch actual
              public archive snapshots to compare past built-up growth alongside your {targetYear} scenario.
            </p>
            <MotionButton
              variant="secondary"
              size="sm"
              disabled={historicalBusy}
              onClick={handleFetchHistoryClick}
            >
              {historicalBusy ? "Fetching Historical Epochs..." : "Load Historical Observations (2016–2026)"}
            </MotionButton>
          </div>
        ) : (
          <>
            <div className="chart-box" style={{ marginTop: 0 }}>
              <PlotlyChart
                theme={theme}
                height={330}
                showDownloadPng={true}
                exportFilename={`landora-ai-timeline-${pred.aoi.aoi_id}-${targetYear}`}
                data={timelineChartData?.traces || []}
                layout={{
                  title: {
                    text: `Built-up Trajectory: Observed Archive vs ${targetYear} Simulated`,
                    font: { size: 14 },
                  },
                  xaxis: { title: "Observation / Simulation Year", dtick: 5 },
                  yaxis: { title: unitMode === "pct" ? "Built-up Share (%)" : "Built-up Area (km²)" },
                  legend: { orientation: "h", y: -0.22 },
                }}
              />
            </div>
            <div className="timeline-chips-row">
              {(historicalData.timeline || []).map((ep) => (
                <span key={ep.year} className="pill-tag pill-teal" title={ep.source}>
                  ✓ {ep.year}: {ep.built_up_km2} km² ({ep.source.split("(")[0].trim()})
                </span>
              ))}
              {(historicalData.missing_years || []).slice(0, 4).map((m) => (
                <span key={m.year} className="pill-tag pill-amber" title={m.reason}>
                  No archive {m.year}
                </span>
              ))}
            </div>
          </>
        )}
      </CollapsibleAnalyticsSection>

      <CollapsibleAnalyticsSection
        id="transitions"
        stepNum="5"
        title="Land-Use Transition Analysis"
        subtitle={`Pixel-by-pixel baseline (${baseYear}) to simulated (${targetYear}) raster transition matrix`}
        icon={Layers}
        isOpen={openSections.transitions}
        onToggle={toggleSection}
        rightBadge={
          tm ? (
            <span className="pill-tag pill-teal">{tm.rows?.length || 0} Active Matrix Flows</span>
          ) : (
            <span className="pill-tag pill-amber">Re-run to compute full matrix</span>
          )
        }
      >
        {!tm ? (
          <div className="empty-inline-box">
            <p className="muted-sm">
              Full 7×7 pixel cross-tabulation transition matrix is computed on fresh prediction runs. Click
              below to compute the complete matrix for {targetYear}.
            </p>
            <MotionButton
              variant="accent"
              size="sm"
              disabled={submittingJob || Boolean(activeJob?.is_active)}
              onClick={() => onRunSimulationForYear?.(targetYear, true)}
            >
              Compute Full Transition Matrix ({targetYear})
            </MotionButton>
          </div>
        ) : (
          <>
            <div className="two-col-analytics">
              <div className="chart-box" style={{ marginTop: 0 }}>
                <PlotlyChart
                  theme={theme}
                  height={370}
                  showDownloadPng={true}
                  exportFilename={`landora-ai-transition-matrix-${pred.aoi.aoi_id}-${targetYear}`}
                  data={[
                    {
                      type: "heatmap",
                      x: tm.labels,
                      y: tm.labels,
                      z: unitMode === "pct" ? tm.matrix_pct : tm.matrix_km2,
                      colorscale: [
                        [0, theme === "dark" ? "#0b1220" : "#f1f5f9"],
                        [0.08, "#0e7490"],
                        [0.35, "#06b6d4"],
                        [0.7, "#14b8a6"],
                        [1, "#22d3ee"],
                      ],
                      text: (unitMode === "pct" ? tm.matrix_pct : tm.matrix_km2).map((row) =>
                        row.map((v) => (v > 0 ? (unitMode === "pct" ? `${v}%` : v.toFixed(3)) : ""))
                      ),
                      texttemplate: "%{text}",
                      hovertemplate:
                        "From %{y} → To %{x}<br>Value: %{z} " +
                        (unitMode === "pct" ? "%" : "km²") +
                        "<extra></extra>",
                      showscale: true,
                    },
                  ]}
                  layout={{
                    margin: { t: 48, r: 24, b: 86, l: 96 },
                    title: {
                      text: `Transition Matrix (${baseYear} Rows → ${targetYear} Cols)`,
                      font: { size: 14 },
                    },
                    xaxis: { title: `To ${targetYear}`, side: "bottom" },
                    yaxis: { title: `From ${baseYear}`, autorange: "reversed" },
                  }}
                />
              </div>

              <div>
                <div className="card-head-row wrap-gap" style={{ marginBottom: 8 }}>
                  <div className="segmented-pills">
                    <button
                      type="button"
                      className={`seg-btn ${transitionFilter === "all" ? "active" : ""}`}
                      onClick={() => setTransitionFilter("all")}
                    >
                      All Flows
                    </button>
                    <button
                      type="button"
                      className={`seg-btn ${transitionFilter === "changed" ? "active" : ""}`}
                      onClick={() => setTransitionFilter("changed")}
                    >
                      Conversions Only
                    </button>
                    <button
                      type="button"
                      className={`seg-btn ${transitionFilter === "persistent" ? "active" : ""}`}
                      onClick={() => setTransitionFilter("persistent")}
                    >
                      Unchanged
                    </button>
                  </div>
                </div>

                <div className="table-wrap" style={{ maxHeight: 315, overflowY: "auto" }}>
                  <table className="compare-table">
                    <thead>
                      <tr>
                        <th>From ({baseYear})</th>
                        <th>To ({targetYear})</th>
                        <th>Area</th>
                        <th>Share</th>
                      </tr>
                    </thead>
                    <tbody>
                      {filteredTmRows.map((row, idx) => (
                        <tr key={`${row.from_key}_${row.to_key}_${idx}`}>
                          <td>
                            <span className="swatch" style={{ backgroundColor: row.from_color, marginRight: 6 }} />
                            {row.from_label}
                          </td>
                          <td>
                            <span className="swatch" style={{ backgroundColor: row.to_color, marginRight: 6 }} />
                            {row.to_label}
                            {row.is_persistent ? (
                              <span className="muted-sm" style={{ marginLeft: 4 }}>
                                (Preserved)
                              </span>
                            ) : (
                              <span className="pill-tag pill-amber" style={{ marginLeft: 6, fontSize: "0.66rem" }}>
                                Converted
                              </span>
                            )}
                          </td>
                          <td className="tabular-nums">{row.area_km2} km²</td>
                          <td className="tabular-nums">{row.percent_of_valid}%</td>
                        </tr>
                      ))}
                      {!filteredTmRows.length && (
                        <tr>
                          <td colSpan={4} className="muted-sm">
                            No transitions match the selected category filter.
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          </>
        )}
      </CollapsibleAnalyticsSection>

      <CollapsibleAnalyticsSection
        id="environmental"
        stepNum="6"
        title="Environmental Impact & Ecological Preservation"
        subtitle="Separates scenario-simulated future impacts from measured historical land changes"
        icon={Leaf}
        isOpen={openSections.environmental}
        onToggle={toggleSection}
        rightBadge={
          <span className="pill-tag pill-teal">
            Protected &amp; Preserved: {env.restricted_areas_preserved_km2} km²
          </span>
        }
      >
        <div className="two-col-analytics">
          <div className="chart-box" style={{ marginTop: 0 }}>
            <PlotlyChart
              theme={theme}
              height={320}
              showDownloadPng={true}
              exportFilename={`landora-ai-environmental-impact-${pred.aoi.aoi_id}-${targetYear}`}
              data={[
                {
                  type: "bar",
                  name: `${baseYear} Observed`,
                  x: ["Forest", "Total Vegetation", "Agriculture", "Water Bodies", "Built-up"],
                  y: [
                    forestBaseKm2,
                    env.vegetation_baseline_km2,
                    env.agriculture_baseline_km2,
                    env.water_baseline_km2 ?? env.water_area_km2,
                    ue.existing_built_up_km2,
                  ],
                  marker: { color: "#14b8a6" },
                },
                {
                  type: "bar",
                  name: `${targetYear} Simulated Scenario`,
                  x: ["Forest", "Total Vegetation", "Agriculture", "Water Bodies", "Built-up"],
                  y: [
                    forestPredKm2,
                    env.vegetation_predicted_km2,
                    env.agriculture_predicted_km2,
                    env.water_area_km2,
                    ue.future_built_up_km2,
                  ],
                  marker: { color: "#f97316" },
                },
              ]}
              layout={{
                barmode: "group",
                title: { text: `Environmental Indicators: Observed vs Simulated (km²)`, font: { size: 14 } },
                yaxis: { title: "Area (km²)" },
                legend: { orientation: "h", y: -0.22 },
              }}
            />
          </div>

          <div className="env-compare-stack">
            <div className="sa-subcard">
              <div className="card-head-row" style={{ marginBottom: 6 }}>
                <strong>Simulated Future Environmental Delta ({baseYear} → {targetYear})</strong>
                <span className="pill-tag pill-amber">Simulated Scenario</span>
              </div>
              <ul className="method-list">
                <li>
                  <strong>Forest Change:</strong> {forestDelta >= 0 ? `+${forestDelta}` : forestDelta} km² ({forestPct}%)
                </li>
                <li>
                  <strong>Combined Vegetation Loss/Gain:</strong>{" "}
                  {env.vegetation_change_km2 >= 0 ? `+${env.vegetation_change_km2}` : env.vegetation_change_km2} km² (
                  {env.vegetation_change_pct}%)
                </li>
                <li>
                  <strong>Agricultural Land Change:</strong>{" "}
                  {env.agriculture_change_km2 >= 0 ? `+${env.agriculture_change_km2}` : env.agriculture_change_km2} km² (
                  {env.agriculture_change_pct}%)
                </li>
                <li>
                  <strong>Water Bodies:</strong> {env.water_area_km2} km² ({env.water_change_pct}% —{" "}
                  <em>protected from allocation</em>)
                </li>
                <li>
                  <strong>Preserved Physical Buffers:</strong> {env.restricted_areas_preserved_km2} km² (Water buffer:{" "}
                  {env.water_and_buffer_km2} km², Steep slope: {env.steep_terrain_km2} km², OSM Protected:{" "}
                  {env.protected_areas_km2 ?? suit?.excluded_breakdown_km2?.protected_areas ?? 0} km²)
                </li>
              </ul>
            </div>

            <div className="sa-subcard">
              <div className="card-head-row" style={{ marginBottom: 6 }}>
                <strong>Observed Historical Change (Measured Satellite Archives)</strong>
                <span className="pill-tag pill-cyan">Observed Data</span>
              </div>
              {historicalData?.conversion_summary?.available ? (
                <ul className="method-list">
                  <li>
                    <strong>Period:</strong> {historicalData.conversion_summary.from_year} →{" "}
                    {historicalData.conversion_summary.to_year}
                  </li>
                  <li>
                    <strong>Observed Built-up Change:</strong>{" "}
                    {historicalData.conversion_summary.built_up_change_km2 >= 0
                      ? `+${historicalData.conversion_summary.built_up_change_km2}`
                      : historicalData.conversion_summary.built_up_change_km2}{" "}
                    km² ({historicalData.conversion_summary.built_up_change_pct}%)
                  </li>
                  <li>
                    <strong>Observed Agri → Built-up:</strong>{" "}
                    {historicalData.conversion_summary.agriculture_to_built_up_km2} km²
                  </li>
                  <li>
                    <strong>Observed Vegetation → Built-up:</strong>{" "}
                    {historicalData.conversion_summary.vegetation_to_built_up_km2} km²
                  </li>
                </ul>
              ) : (
                <p className="muted-sm">
                  Run Historical Analysis above to compare real multi-year satellite change alongside your
                  projected scenario.
                </p>
              )}
            </div>
          </div>
        </div>
      </CollapsibleAnalyticsSection>

      <CollapsibleAnalyticsSection
        id="suitability"
        stepNum="7"
        title="Development Suitability Breakdown"
        subtitle="Physical suitability classes & protected exclusions inside confirmed polygon (distinct from projected growth)"
        icon={MapPin}
        isOpen={openSections.suitability}
        onToggle={toggleSection}
        rightBadge={
          <span className="pill-tag pill-cyan">
            Developable: {suit?.developable_area_km2 ?? 0} km² • Mean: {suit?.mean_suitability ?? 0}
          </span>
        }
      >
        <div className="disclaimer-box" style={{ marginBottom: 12 }}>
          <Activity size={16} className="accent-cyan shrink-0" />
          <span>
            <strong>Important GIS Distinction:</strong> Suitability scores represent relative physical
            developability (roads, existing built-up proximity, terrain slope, land-cover weights). High
            suitability does NOT automatically mean an area will develop unless scenario growth demand allocates
            it.
          </span>
          {onOpenSuitabilityOnMap && (
            <MotionButton variant="secondary" size="sm" onClick={onOpenSuitabilityOnMap}>
              Inspect on Map
            </MotionButton>
          )}
        </div>

        <div className="two-col-analytics">
          <div className="chart-box" style={{ marginTop: 0 }}>
            <PlotlyChart
              theme={theme}
              height={320}
              showDownloadPng={true}
              exportFilename={`landora-ai-suitability-bands-${pred.aoi.aoi_id}`}
              data={[
                {
                  type: "bar",
                  x: [
                    "High Suitability (≥0.65)",
                    "Moderate (0.40–0.65)",
                    "Low (<0.40)",
                    "Restricted / Excluded",
                  ],
                  y: [
                    suit?.suitability_bands_km2?.high_suitability ?? 0,
                    suit?.suitability_bands_km2?.moderate_suitability ?? 0,
                    suit?.suitability_bands_km2?.low_suitability ?? 0,
                    suitTotalExcluded,
                  ],
                  marker: { color: ["#14b8a6", "#06b6d4", "#64748b", "#ef4444"] },
                  hovertemplate: "%{x}<br>Area: %{y} km²<extra></extra>",
                },
              ]}
              layout={{
                title: { text: "Suitability Classes & Excluded Land (km²)", font: { size: 14 } },
                yaxis: { title: "Area (km²)" },
              }}
            />
          </div>

          <div className="chart-box" style={{ marginTop: 0 }}>
            <PlotlyChart
              theme={theme}
              height={320}
              showDownloadPng={true}
              exportFilename={`landora-ai-suitability-histogram-${pred.aoi.aoi_id}`}
              data={[
                {
                  type: "bar",
                  name: "Developable Histogram",
                  x: suit?.histogram?.bins || [],
                  y: suit?.histogram?.area_km2 || [],
                  marker: { color: "#3b82f6" },
                },
              ]}
              layout={{
                title: { text: "Suitability Score Frequency Histogram (km²)", font: { size: 14 } },
                xaxis: { title: "Suitability Score Bin (0.0 – 1.0)" },
                yaxis: { title: "Area (km²)" },
              }}
            />
          </div>
        </div>
      </CollapsibleAnalyticsSection>

      <CollapsibleAnalyticsSection
        id="quality"
        stepNum="8"
        title="Data Quality, Validation & Methodology"
        subtitle="Audit metadata: observation dates, valid coverage, classification confidence & model limitations"
        icon={ShieldCheck}
        isOpen={openSections.quality}
        onToggle={toggleSection}
        rightBadge={
          <span className={`pill-tag ${pred.validation_checks?.passed ? "pill-teal" : "pill-amber"}`}>
            {pred.validation_checks?.checks_passed ?? 0}/{pred.validation_checks?.total_checks ?? 0} Checks
          </span>
        }
      >
        <ul className="method-list">
          <li>
            <strong>Dataset Source &amp; Observation Year:</strong> {pred.baseline_source} (Observed{" "}
            {baseYear})
          </li>
          <li>
            <strong>Actual Observation Dates:</strong>{" "}
            {(bQual.observation_dates || []).join(", ") || "Annual archive composite"}
          </li>
          <li>
            <strong>Spatial Resolution &amp; CRS:</strong> {bQual.resolution_m ?? 10} m • EPSG:
            {pred.aoi.utm_epsg} ({pred.prediction_details.utm_zone_label})
          </li>
          <li>
            <strong>Valid Coverage &amp; Confidence:</strong> {bQual.valid_coverage_pct ?? 100}% valid (
            {bQual.missing_pixels_pct ?? 0}% missing/masked)
            {bQual.mean_confidence != null
              ? ` • Mean confidence: ${Math.round(bQual.mean_confidence * 100)}%`
              : ""}
          </li>
          <li>
            <strong>Sources:</strong> {(pred.prediction_details.data_sources || []).join(" • ")}
          </li>
          {historicalData?.backtest_validation?.available && (
            <li>
              <strong>Historical Back-Test Accuracy ({historicalData.backtest_validation.t0_year} →{" "}
              {historicalData.backtest_validation.t1_year}):</strong>{" "}
              {historicalData.backtest_validation.overall_accuracy_pct}% overall accuracy, Built-up IoU{" "}
              {historicalData.backtest_validation.built_up_iou}
            </li>
          )}
        </ul>
        <strong className="method-subhead">Model Assumptions &amp; Limitations</strong>
        <ul className="method-list">
          {(pred.prediction_details.limitations || []).map((l, i) => (
            <li key={i}>{l}</li>
          ))}
        </ul>
      </CollapsibleAnalyticsSection>
    </div>
  );
}
