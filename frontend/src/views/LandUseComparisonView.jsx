import { useEffect, useState } from "react";
import { AlertTriangle, GitCompareArrows, Play, ShieldCheck } from "lucide-react";
import MapView from "../components/MapView.jsx";
import PlotlyChart from "../components/PlotlyChart.jsx";
import { MotionButton, MotionCard, SkeletonBlock } from "../components/ui/MotionPrimitives.jsx";
import { assessAoiBaseline, fetchLatestFutureSimulation, runFutureSimulation } from "../services/api.js";

const YEARS = [2030, 2040, 2050];
const SCENARIOS = [
  { key: "low", label: "Low Growth" },
  { key: "medium", label: "Medium Growth" },
  { key: "high", label: "High Growth" },
];

export default function LandUseComparisonView({
  confirmedAoi,
  weights,
  theme,
  defaultBasemap,
  defaultOpacity,
  onNavigate,
  onToast,
}) {
  const [selectedYears, setSelectedYears] = useState([2030, 2040, 2050]);
  const [activeScenario, setActiveScenario] = useState("medium");
  const [activeMapYear, setActiveMapYear] = useState(2030);
  const [mapLayerMode, setMapLayerMode] = useState("predicted");
  const [assumptions, setAssumptions] = useState({
    low_annual_rate_pct: 1.0,
    medium_annual_rate_pct: 2.2,
    high_annual_rate_pct: 4.0,
    neighborhood_weight: 0.22,
  });
  const [simResult, setSimResult] = useState(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!confirmedAoi) {
      setSimResult(null);
      return;
    }
    fetchLatestFutureSimulation(confirmedAoi.aoi_id)
      .then((res) => {
        if (res?.scenarios && res?.selected_years) {
          setSimResult(res);
          setActiveMapYear(res.selected_years[0] || 2030);
        } else {
          setSimResult(null);
        }
      })
      .catch(() => setSimResult(null));
  }, [confirmedAoi]);

  function toggleYear(yr) {
    if (selectedYears.includes(yr)) {
      if (selectedYears.length === 1) return;
      setSelectedYears(selectedYears.filter((y) => y !== yr));
    } else {
      setSelectedYears([...selectedYears, yr].sort((a, b) => a - b));
    }
  }

  async function handleRunComparison() {
    if (!confirmedAoi) {
      onToast?.("error", "Confirm a custom polygon area first.");
      return;
    }
    try {
      setLoading(true);
      await assessAoiBaseline(confirmedAoi.aoi_id, {
        include_dem: true,
        include_buildings: true,
        force_refresh: false,
      });
      const res = await runFutureSimulation(confirmedAoi.aoi_id, {
        years: selectedYears,
        scenarios: ["low", "medium", "high"],
        weights,
        assumptions,
      });
      setSimResult(res);
      setActiveMapYear(res.selected_years[0] || 2030);
      setMapLayerMode("predicted");
      onToast?.("success", "Cumulative multi-scenario comparison completed.");
    } catch (err) {
      onToast?.("error", `Comparison failed: ${err.message}`);
    } finally {
      setLoading(false);
    }
  }

  if (!confirmedAoi) {
    return (
      <MotionCard hover={false}>
        <div className="empty-aoi-banner">
          <AlertTriangle size={18} className="accent-amber shrink-0" />
          <div>
            <h3>No Study Polygon Selected</h3>
            <p className="muted-sm">
              Select a location on the 3D globe and draw/confirm your custom polygon first to compare
              Low, Medium, and High growth scenarios.
            </p>
            <MotionButton variant="primary" size="sm" onClick={() => onNavigate("globe")}>
              Return to 3D Globe →
            </MotionButton>
          </div>
        </div>
      </MotionCard>
    );
  }

  const simYears = simResult?.selected_years || [];
  const activeScData = simResult?.scenarios?.[activeScenario];
  const mapEntry = activeScData?.years?.[String(activeMapYear)];
  const customOverlay = mapEntry?.overlay
    ? {
        url: mapEntry.overlay.url,
        bounds: mapEntry.overlay.bounds,
        label: `${activeScData.label} — ${activeMapYear}`,
        year: activeMapYear,
        showNewUrban: true,
        cacheTag: `${simResult.sim_id}_${activeScenario}_${activeMapYear}`,
        symbolQuery: {
          year: activeMapYear,
          scenario: activeScenario,
          hasSim: true,
        },
      }
    : null;

  const baseYear = simResult?.baseline_year || 2026;
  const baselineStats = simResult?.baseline_stats;
  const xYears = simResult ? [String(baseYear), ...simYears.map(String)] : [];
  const scenarioColors = { low: "#14b8a6", medium: "#06b6d4", high: "#f97316" };

  return (
    <div className="view-stack">
      <MotionCard hover={false}>
        <div className="card-head-row wrap-gap">
          <div>
            <div className="title-with-icon">
              <GitCompareArrows size={18} className="accent-cyan" />
              <h3>Multi-Scenario Cumulative Comparison (Low • Medium • High)</h3>
            </div>
            <p className="muted-sm">
              Cumulative expansion from the verified baseline for <strong>{confirmedAoi.name}</strong> (
              {confirmedAoi.area_km2} km²).
            </p>
          </div>
          <MotionButton
            variant="accent"
            size="md"
            disabled={loading}
            onClick={handleRunComparison}
          >
            <Play size={15} />
            {loading ? "Running Scenarios..." : "Run Multi-Scenario Comparison"}
          </MotionButton>
        </div>

        <div className="comparison-controls-grid" style={{ marginTop: 14 }}>
          <div>
            <span className="field-label" style={{ marginBottom: 6 }}>
              Cumulative Horizon Years
            </span>
            <div className="chip-wrap">
              {YEARS.map((yr) => (
                <button
                  key={yr}
                  type="button"
                  className={`aoi-chip-btn ${selectedYears.includes(yr) ? "active" : ""}`}
                  onClick={() => toggleYear(yr)}
                >
                  {yr}
                </button>
              ))}
            </div>
          </div>

          <div className="rates-grid-3">
            <label className="field-label">
              Low Rate (%/yr)
              <input
                type="number"
                step="0.1"
                min="0.1"
                max="15"
                className="text-input"
                value={assumptions.low_annual_rate_pct}
                onChange={(e) =>
                  setAssumptions({ ...assumptions, low_annual_rate_pct: Number(e.target.value) })
                }
              />
            </label>
            <label className="field-label">
              Medium Rate (%/yr)
              <input
                type="number"
                step="0.1"
                min="0.1"
                max="15"
                className="text-input"
                value={assumptions.medium_annual_rate_pct}
                onChange={(e) =>
                  setAssumptions({ ...assumptions, medium_annual_rate_pct: Number(e.target.value) })
                }
              />
            </label>
            <label className="field-label">
              High Rate (%/yr)
              <input
                type="number"
                step="0.1"
                min="0.1"
                max="15"
                className="text-input"
                value={assumptions.high_annual_rate_pct}
                onChange={(e) =>
                  setAssumptions({ ...assumptions, high_annual_rate_pct: Number(e.target.value) })
                }
              />
            </label>
          </div>
        </div>
      </MotionCard>

      {loading && (
        <MotionCard hover={false}>
          <SkeletonBlock height={320} width="100%" />
        </MotionCard>
      )}

      {simResult && baselineStats && (
        <>
          <div className="comparison-toolbar">
            <div className="chip-wrap">
              {SCENARIOS.map((sc) => (
                <button
                  key={sc.key}
                  type="button"
                  className={`aoi-chip-btn ${activeScenario === sc.key ? "active" : ""}`}
                  onClick={() => setActiveScenario(sc.key)}
                >
                  {sc.label}
                </button>
              ))}
            </div>
            <div className="chip-wrap">
              {simYears.map((yr) => (
                <button
                  key={yr}
                  type="button"
                  className={`aoi-chip-btn ${activeMapYear === yr ? "active" : ""}`}
                  onClick={() => setActiveMapYear(yr)}
                >
                  Map: {yr}
                </button>
              ))}
            </div>
          </div>

          <MapView
            confirmedAoi={confirmedAoi}
            customOverlay={customOverlay}
            mapLayerMode={mapLayerMode}
            onChangeMapLayerMode={setMapLayerMode}
            defaultBasemap={defaultBasemap}
            defaultOpacity={defaultOpacity}
            minHeight={420}
            legendTitleOverride={`${activeScData?.label || activeScenario} — ${activeMapYear}`}
          />

          <div className="two-col-equal">
            <MotionCard hover={false}>
              <h3>Scenario Built-up Trajectory</h3>
              <PlotlyChart
                theme={theme}
                data={(simResult.selected_scenarios || []).map((scKey) => {
                  const sc = simResult.scenarios[scKey];
                  return {
                    type: "bar",
                    name: sc.label,
                    x: xYears,
                    y: [
                      baselineStats.built_up_km2,
                      ...simYears.map((y) => sc.years[String(y)]?.stats?.built_up_km2 ?? 0),
                    ],
                    marker: { color: scenarioColors[scKey] || "#06b6d4" },
                  };
                })}
                layout={{
                  barmode: "group",
                  title: { text: `Built-up Comparison (${baseYear} Baseline → Target Years)`, font: { size: 14 } },
                  yaxis: { title: "Area (km²)" },
                  legend: { orientation: "h", y: -0.22 },
                }}
              />
            </MotionCard>

            <MotionCard hover={false}>
              <h3>Agriculture &amp; Vegetation Impact ({activeScData?.label})</h3>
              <PlotlyChart
                theme={theme}
                data={[
                  {
                    type: "scatter",
                    mode: "lines+markers",
                    name: "Agriculture (km²)",
                    x: xYears,
                    y: [
                      baselineStats.agriculture_km2,
                      ...simYears.map(
                        (y) => activeScData?.years[String(y)]?.stats?.agriculture_km2 ?? 0
                      ),
                    ],
                    line: { color: "#f096ff", width: 2.5 },
                  },
                  {
                    type: "scatter",
                    mode: "lines+markers",
                    name: "Vegetation (km²)",
                    x: xYears,
                    y: [
                      baselineStats.vegetation_km2,
                      ...simYears.map(
                        (y) => activeScData?.years[String(y)]?.stats?.vegetation_km2 ?? 0
                      ),
                    ],
                    line: { color: "#22c55e", width: 2.5 },
                  },
                ]}
                layout={{
                  title: { text: "Cumulative Non-Urban Land Change", font: { size: 14 } },
                  yaxis: { title: "Area (km²)" },
                  legend: { orientation: "h", y: -0.22 },
                }}
              />
            </MotionCard>
          </div>

          <MotionCard hover={false}>
            <div className="disclaimer-box">
              <ShieldCheck size={16} className="accent-cyan shrink-0" />
              <div>
                <strong>Scenario Transparency ({simResult.baseline_source || baseYear}):</strong>{" "}
                {simResult.disclaimer}
              </div>
            </div>
          </MotionCard>
        </>
      )}
    </div>
  );
}
