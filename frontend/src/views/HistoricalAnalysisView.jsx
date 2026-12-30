import { useState } from "react";
import { AlertTriangle, CalendarX2, Clock, Download, Layers, ShieldCheck } from "lucide-react";
import MapView from "../components/MapView.jsx";
import PlotlyChart from "../components/PlotlyChart.jsx";
import AnimatedNumber from "../components/ui/AnimatedNumber.jsx";
import { MotionButton, MotionCard, SkeletonBlock } from "../components/ui/MotionPrimitives.jsx";
import { analyzeHistoricalTimeline } from "../services/api.js";

export default function HistoricalAnalysisView({
  confirmedAoi,
  theme,
  defaultBasemap,
  defaultOpacity,
  onNavigate,
  onToast,
  historicalData,
  onSetHistoricalData,
}) {
  const [loading, setLoading] = useState(false);
  const [activeEpochYear, setActiveEpochYear] = useState(null);
  const [mapLayerMode, setMapLayerMode] = useState("predicted");

  async function handleRunTimeline() {
    if (!confirmedAoi) {
      onToast?.("error", "Please confirm a custom polygon first.");
      return;
    }
    try {
      setLoading(true);
      const res = await analyzeHistoricalTimeline(confirmedAoi.aoi_id);
      onSetHistoricalData?.(res);
      const yrs = res?.available_years || [];
      if (yrs.length) setActiveEpochYear(yrs[yrs.length - 1]);
      setMapLayerMode("predicted");
      onToast?.("success", `Analyzed ${yrs.length} observed historical epochs (2016–2026).`);
    } catch (err) {
      onToast?.("error", `Historical timeline analysis failed: ${err.message}`);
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
              Select a location on the 3D Earth and draw/confirm your custom polygon first to check
              real 2016–2026 historical observations inside that boundary.
            </p>
            <MotionButton variant="primary" size="sm" onClick={() => onNavigate("globe")}>
              Return to 3D Globe →
            </MotionButton>
          </div>
        </div>
      </MotionCard>
    );
  }

  const timeline = historicalData?.timeline || [];
  const missingYears = historicalData?.missing_years || [];
  const conv = historicalData?.conversion_summary;
  const activeEntry =
    timeline.find((t) => t.year === activeEpochYear) || timeline[timeline.length - 1] || null;

  const customOverlay = activeEntry?.overlay
    ? {
        url: activeEntry.overlay.url,
        bounds: activeEntry.overlay.bounds,
        label: `Observed ${activeEntry.year}`,
        year: activeEntry.year,
        showNewUrban: false,
        cacheTag: `hist_${confirmedAoi.aoi_id}_${activeEntry.year}`,
      }
    : null;

  const earliest = timeline[0];
  const latest = timeline[timeline.length - 1];

  return (
    <div className="view-stack">
      <MotionCard hover={false}>
        <div className="card-head-row wrap-gap">
          <div>
            <div className="title-with-icon">
              <Clock size={18} className="accent-cyan" />
              <h3>Historical Analysis (2016–2026 Observations)</h3>
            </div>
            <p className="muted-sm">
              Checks real public archives inside <strong>{confirmedAoi.name}</strong> (
              {confirmedAoi.area_km2} km²): GLC_FCS30D (2016, 2019), ESA WorldCover (2021), Impact
              Observatory 10 m LULC (2023), and Sentinel-2 L2A (2026). Missing years are disclosed explicitly.
            </p>
          </div>
          <MotionButton
            variant="accent"
            size="md"
            disabled={loading}
            onClick={handleRunTimeline}
          >
            <Download size={15} />
            {loading ? "Analyzing 2016–2026 Epochs..." : "Analyze Historical Observations"}
          </MotionButton>
        </div>

        {timeline.length > 0 && (
          <div className="kpi-grid-4" style={{ marginTop: 14 }}>
            <div className="kpi-tile">
              <span>Available Epochs</span>
              <strong>{timeline.length} observed</strong>
              <small>{timeline.map((t) => t.year).join(", ")}</small>
            </div>
            <div className="kpi-tile">
              <span>Earliest Built-up ({earliest?.year})</span>
              <strong>
                <AnimatedNumber value={earliest?.built_up_km2} decimals={2} suffix=" km²" />
              </strong>
              <small>{earliest?.source}</small>
            </div>
            <div className="kpi-tile">
              <span>Latest Built-up ({latest?.year})</span>
              <strong>
                <AnimatedNumber value={latest?.built_up_km2} decimals={2} suffix=" km²" />
              </strong>
              <small>{latest?.source}</small>
            </div>
            <div className="kpi-tile">
              <span>Observed Urban Change</span>
              <strong>
                {conv?.available
                  ? `${conv.built_up_change_km2 >= 0 ? "+" : ""}${conv.built_up_change_km2} km²`
                  : "—"}
              </strong>
              <small>
                {conv?.available
                  ? `${conv.from_year} → ${conv.to_year} (${conv.built_up_change_pct >= 0 ? "+" : ""}${conv.built_up_change_pct}%)`
                  : "Need ≥2 epochs"}
              </small>
            </div>
          </div>
        )}
      </MotionCard>

      {loading && (
        <MotionCard hover={false}>
          <SkeletonBlock height={28} width={280} />
          <div style={{ height: 12 }} />
          <SkeletonBlock height={300} width="100%" />
        </MotionCard>
      )}

      {timeline.length > 0 && (
        <>
          <div className="epoch-switcher-bar">
            <span className="muted-sm">Inspect Verified Historical Layer:</span>
            <div className="chip-wrap">
              {timeline.map((ep) => (
                <button
                  key={ep.year}
                  type="button"
                  className={`aoi-chip-btn ${activeEntry?.year === ep.year ? "active" : ""}`}
                  onClick={() => {
                    setActiveEpochYear(ep.year);
                    setMapLayerMode("predicted");
                  }}
                >
                  {ep.year} ({ep.resolution_m}m)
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
            minHeight={440}
            legendTitleOverride={`Observed ${activeEntry?.year} (${activeEntry?.source})`}
          />

          <div className="two-col-equal">
            <MotionCard hover={false}>
              <div className="title-with-icon" style={{ marginBottom: 10 }}>
                <Layers size={16} className="accent-cyan" />
                <h3>Built-up Growth Timeline</h3>
              </div>
              <PlotlyChart
                theme={theme}
                data={[
                  {
                    type: "bar",
                    name: "Observed Built-up Area",
                    x: timeline.map((t) => `${t.year} (${t.resolution_m}m)`),
                    y: timeline.map((t) => t.built_up_km2),
                    marker: { color: "#06b6d4" },
                  },
                ]}
                layout={{
                  title: { text: "Observed Historical Built-up Area (km²)", font: { size: 14 } },
                  yaxis: { title: "Area (km²)" },
                }}
              />
            </MotionCard>

            <MotionCard hover={false}>
              <div className="title-with-icon" style={{ marginBottom: 10 }}>
                <Clock size={16} className="accent-teal" />
                <h3>Land-Cover Composition Across Epochs</h3>
              </div>
              <PlotlyChart
                theme={theme}
                data={[
                  { key: "built_up_km2", label: "Built-up", color: "#ef4444" },
                  { key: "agriculture_km2", label: "Agriculture", color: "#f096ff" },
                  { key: "vegetation_km2", label: "Vegetation", color: "#22c55e" },
                  { key: "water_km2", label: "Water", color: "#3b82f6" },
                  { key: "other_km2", label: "Other", color: "#94a3b8" },
                ].map((cat) => ({
                  type: "bar",
                  name: cat.label,
                  x: timeline.map((t) => String(t.year)),
                  y: timeline.map((t) => t[cat.key]),
                  marker: { color: cat.color },
                }))}
                layout={{
                  barmode: "stack",
                  title: { text: "Observed Land-Cover Distribution (km²)", font: { size: 14 } },
                  yaxis: { title: "Area (km²)" },
                  legend: { orientation: "h", y: -0.22 },
                }}
              />
            </MotionCard>
          </div>

          <MotionCard hover={false}>
            <h3>Actual Observation Dates &amp; Missing Years Disclosure</h3>
            <div className="table-wrap" style={{ marginTop: 10 }}>
              <table className="compare-table">
                <thead>
                  <tr>
                    <th>Year</th>
                    <th>Dataset Source</th>
                    <th>Res.</th>
                    <th>Observation Dates</th>
                    <th>Valid Coverage</th>
                    <th>Built-up Area</th>
                  </tr>
                </thead>
                <tbody>
                  {timeline.map((t) => (
                    <tr key={t.year}>
                      <td><strong>{t.year}</strong></td>
                      <td>{t.source}</td>
                      <td>{t.resolution_m} m</td>
                      <td className="muted-sm">{(t.observation_dates || []).join(", ")}</td>
                      <td className="tabular-nums">{t.valid_coverage_pct}%</td>
                      <td className="tabular-nums">{t.built_up_km2} km²</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {missingYears.length > 0 && (
              <div className="baseline-fallback-box" style={{ marginTop: 14 }}>
                <div className="title-with-icon" style={{ marginBottom: 6 }}>
                  <CalendarX2 size={15} className="accent-amber" />
                  <strong>Unavailable / Missing Historical Years</strong>
                </div>
                <ul className="method-list" style={{ margin: 0 }}>
                  {missingYears.map((m) => (
                    <li key={m.year}>
                      <strong>{m.year}:</strong> {m.reason}
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {conv?.available && (
              <div className="disclaimer-box" style={{ marginTop: 14 }}>
                <ShieldCheck size={16} className="accent-cyan shrink-0" />
                <div>
                  <strong>Observed Conversions ({conv.from_year} → {conv.to_year}):</strong>{" "}
                  Agriculture → Built-up: <strong>{conv.agriculture_to_built_up_km2} km²</strong> •
                  Vegetation → Built-up: <strong>{conv.vegetation_to_built_up_km2} km²</strong> •
                  Other → Built-up: <strong>{conv.other_to_built_up_km2} km²</strong>. {conv.note}
                </div>
              </div>
            )}
          </MotionCard>

          <MotionCard hover={false}>
            <div className="card-head-row wrap-gap" style={{ marginBottom: 10 }}>
              <div>
                <div className="title-with-icon">
                  <ShieldCheck size={17} className="accent-teal" />
                  <h3>Historical Back-Testing &amp; Model Validation</h3>
                </div>
                <p className="muted-sm">
                  Evaluates spatial suitability prediction using earlier observed 10 m maps tested against independent later observed maps.
                </p>
              </div>
              {historicalData?.backtest_validation?.available && (
                <span className="pill-tag pill-teal">
                  {historicalData.backtest_validation.t0_year} →{" "}
                  {historicalData.backtest_validation.t1_year} Validated
                </span>
              )}
            </div>

            {historicalData?.backtest_validation?.available ? (
              <>
                <div className="kpi-grid-4">
                  <div className="kpi-tile">
                    <span>Overall Accuracy</span>
                    <strong>{historicalData.backtest_validation.overall_accuracy_pct}%</strong>
                    <small>
                      {historicalData.backtest_validation.pixels_evaluated} 10m pixels evaluated
                    </small>
                  </div>
                  <div className="kpi-tile">
                    <span>Built-up Class IoU</span>
                    <strong>
                      {historicalData.backtest_validation.built_up_iou !== null &&
                      historicalData.backtest_validation.built_up_iou !== undefined
                        ? historicalData.backtest_validation.built_up_iou
                        : "N/A"}
                    </strong>
                    <small>Intersection over Union</small>
                  </div>
                  <div className="kpi-tile">
                    <span>Urban Change Agreement</span>
                    <strong>
                      {historicalData.backtest_validation.built_up_change_agreement_pct !== null &&
                      historicalData.backtest_validation.built_up_change_agreement_pct !== undefined
                        ? `${historicalData.backtest_validation.built_up_change_agreement_pct}%`
                        : "0 new obs."}
                    </strong>
                    <small>
                      Obs: {historicalData.backtest_validation.observed_new_urban_km2} km² • Sim:{" "}
                      {historicalData.backtest_validation.simulated_new_urban_km2} km²
                    </small>
                  </div>
                  <div className="kpi-tile">
                    <span>Reference Comparison</span>
                    <strong style={{ fontSize: "0.86rem" }}>
                      {historicalData.backtest_validation.t0_year} →{" "}
                      {historicalData.backtest_validation.t1_year}
                    </strong>
                    <small>{historicalData.backtest_validation.t1_source}</small>
                  </div>
                </div>

                {historicalData.backtest_validation.per_class_metrics?.length > 0 && (
                  <div className="table-wrap" style={{ marginTop: 14 }}>
                    <table className="compare-table">
                      <thead>
                        <tr>
                          <th>Land Class</th>
                          <th>Precision</th>
                          <th>Recall</th>
                          <th>F1 Score</th>
                          <th>IoU</th>
                          <th>Support (px)</th>
                        </tr>
                      </thead>
                      <tbody>
                        {historicalData.backtest_validation.per_class_metrics.map((m) => (
                          <tr key={m.class}>
                            <td><strong>{m.class}</strong></td>
                            <td className="tabular-nums">{m.precision_pct}%</td>
                            <td className="tabular-nums">{m.recall_pct}%</td>
                            <td className="tabular-nums">{m.f1_pct}%</td>
                            <td className="tabular-nums">{m.iou}</td>
                            <td className="tabular-nums">{m.support_pixels}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}

                {historicalData.backtest_validation.confusion_matrix?.labels && (
                  <div className="table-wrap" style={{ marginTop: 14 }}>
                    <strong style={{ fontSize: "0.8rem", display: "block", marginBottom: 6 }}>
                      Confusion Matrix (Rows = Actual {historicalData.backtest_validation.t1_year} • Columns = Predicted)
                    </strong>
                    <table className="compare-table">
                      <thead>
                        <tr>
                          <th>Actual \ Pred</th>
                          {historicalData.backtest_validation.confusion_matrix.labels.map((lbl) => (
                            <th key={lbl}>{lbl}</th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {historicalData.backtest_validation.confusion_matrix.matrix.map((row, rIdx) => (
                          <tr key={historicalData.backtest_validation.confusion_matrix.labels[rIdx]}>
                            <td>
                              <strong>
                                {historicalData.backtest_validation.confusion_matrix.labels[rIdx]}
                              </strong>
                            </td>
                            {row.map((val, cIdx) => (
                              <td
                                key={cIdx}
                                className="tabular-nums"
                                style={
                                  rIdx === cIdx && val > 0
                                    ? { color: "#2dd4bf", fontWeight: 700 }
                                    : undefined
                                }
                              >
                                {val}
                              </td>
                            ))}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}

                <p className="muted-sm" style={{ marginTop: 10 }}>
                  {historicalData.backtest_validation.note}
                </p>
              </>
            ) : (
              <div className="baseline-fallback-box">
                <strong>Back-testing Unavailable for Current Polygon:</strong>{" "}
                <span className="muted-sm">
                  {historicalData?.backtest_validation?.reason ||
                    "Needs at least two compatible 10m historical reference maps."}
                </span>
              </div>
            )}
          </MotionCard>
        </>
      )}
    </div>
  );
}
