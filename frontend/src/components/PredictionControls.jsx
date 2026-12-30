import { useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  AlertTriangle,
  Calendar,
  CheckCircle2,
  ChevronDown,
  Clock,
  Loader2,
  MapPin,
  Play,
  ShieldCheck,
  Sliders,
} from "lucide-react";
import { GisProgressBanner, MotionButton, PAGE_EASE } from "./ui/MotionPrimitives.jsx";

export const FUTURE_TARGET_YEARS = [2031, 2036, 2041, 2046, 2051, 2056, 2061, 2066, 2071, 2076];

const AVAILABILITY_STAGES = [
  { num: 1, label: "1. Cache" },
  { num: 2, label: "2. Sentinel-2" },
  { num: 3, label: "3. Copernicus" },
  { num: 4, label: "4. Coverage" },
  { num: 5, label: "5. Select" },
  { num: 6, label: "6. Download" },
  { num: 7, label: "7. Validate" },
];

const GROWTH_PROFILES = [
  { key: "low", label: "Low Growth (1.0% / yr assumed)", rate: 1.0 },
  { key: "moderate", label: "Moderate Growth (2.0% / yr assumed)", rate: 2.0 },
  { key: "high", label: "High Growth (3.5% / yr assumed)", rate: 3.5 },
];

export default function PredictionControls({
  selectedYear,
  onChangeYear,
  growthProfile,
  onChangeGrowthProfile,
  customRate,
  onChangeCustomRate,
  weights,
  onChangeWeights,
  confirmedAoi,
  baselineAssessment,
  assessingBaseline = false,
  availabilityJob = null,
  fallbackConfirmed = false,
  onChangeFallbackConfirmed,
  onPrepareBaselineRaster,
  preparingRaster = false,
  onReassessBaseline,
  onRunHistoricalAnalysis,
  onRunPrediction,
  onGoToAreaSelection,
  busyStep,
  progressStep = 1,
  activeJob = null,
  submittingJob = false,
  onCancelJob,
  onRetryJob,
}) {
  const [showAdvanced, setShowAdvanced] = useState(false);

  const validTargetYears = FUTURE_TARGET_YEARS;
  const effectiveYear = validTargetYears.includes(Number(selectedYear)) ? Number(selectedYear) : 2031;

  const actualBaselineYear =
    baselineAssessment?.baseline_year ||
    baselineAssessment?.baseline_quality?.baseline_year ||
    null;
  const bQuality = baselineAssessment?.baseline_quality || {};
  const horizonFromBaseline = actualBaselineYear ? effectiveYear - actualBaselineYear : null;

  const totalW =
    weights.road_proximity +
    weights.urban_proximity +
    weights.landcover_suitability +
    weights.terrain_slope;
  const pct = (v) => (totalW > 0 ? Math.round((v / totalW) * 100) : 0);

  return (
    <div className="workspace-controls-stack">
      {/* 1. Selected Area + Baseline Data Availability (2026 preferred) */}
      <section className="saas-card">
        <div className="card-head-row">
          <div className="title-with-icon">
            <ShieldCheck size={16} className="accent-cyan" />
            <h3>Selected Area &amp; Baseline Check</h3>
          </div>
          {actualBaselineYear && (
            <span className={`pill-tag ${bQuality.is_2026_validated ? "pill-teal" : "pill-amber"}`}>
              Baseline: {actualBaselineYear}
            </span>
          )}
        </div>

        {!confirmedAoi ? (
          <div className="empty-aoi-banner">
            <AlertTriangle size={16} className="accent-amber shrink-0" />
            <div>
              <strong>No custom polygon confirmed</strong>
              <p className="muted-sm">
                Draw and confirm a custom polygon on the satellite map before configuring simulations.
              </p>
              {onGoToAreaSelection && (
                <button type="button" className="link-btn" onClick={onGoToAreaSelection}>
                  Go to Polygon Map →
                </button>
              )}
            </div>
          </div>
        ) : (
          <>
            <div className="selected-aoi-card">
              <div className="aoi-card-top">
                <MapPin size={14} className="accent-cyan shrink-0" />
                <strong>{confirmedAoi.name}</strong>
              </div>
              <div className="aoi-card-meta">
                <span>{confirmedAoi.area_km2} km² polygon</span>
                <span>EPSG:{confirmedAoi.utm_epsg}</span>
                <span>Confirmed</span>
              </div>
            </div>

            {assessingBaseline ? (
              <div className="avail-progress-box" style={{ marginTop: 12 }}>
                <div className="card-head-row" style={{ marginBottom: 6 }}>
                  <div className="gis-progress-title">
                    <Loader2 size={14} className="spin-icon accent-cyan" />
                    <span className="muted-sm">
                      {availabilityJob?.message || "1. Checking local dataset cache..."}
                    </span>
                  </div>
                  <span className="pill-tag pill-cyan">
                    {availabilityJob?.progress_pct ?? 10}%
                  </span>
                </div>
                <div className="progress-track" style={{ marginBottom: 8 }}>
                  <div
                    className="progress-fill"
                    style={{ width: `${Math.max(8, availabilityJob?.progress_pct ?? 10)}%` }}
                  />
                </div>
                <div className="avail-stages-row">
                  {AVAILABILITY_STAGES.slice(0, 5).map((st) => {
                    const activeStage = Number(availabilityJob?.stage_num || 1);
                    const done = st.num < activeStage || availabilityJob?.status === "completed";
                    const curr = st.num === activeStage && availabilityJob?.status !== "completed";
                    return (
                      <span
                        key={st.num}
                        className={`avail-stage-chip ${done ? "is-done" : ""} ${curr ? "is-curr" : ""}`}
                      >
                        {st.label}
                      </span>
                    );
                  })}
                </div>
              </div>
            ) : baselineAssessment ? (
              <div
                className={
                  baselineAssessment.available === false
                    ? "baseline-fallback-box"
                    : baselineAssessment.is_2026_available || bQuality.is_2026_validated
                    ? "baseline-ok-box"
                    : "baseline-fallback-box"
                }
                style={{ marginTop: 12 }}
              >
                <div className="card-head-row" style={{ marginBottom: 6, gap: 6, flexWrap: "wrap" }}>
                  <strong style={{ fontSize: "0.82rem" }}>
                    {baselineAssessment.available === false ? (
                      <span className="status-pending">
                        <AlertTriangle size={14} /> No 2026 / Archive Coverage Found
                      </span>
                    ) : baselineAssessment.is_2026_available || bQuality.is_2026_validated ? (
                      <span className="status-ok">
                        <CheckCircle2 size={14} /> Found: 2026 Sentinel-2 L2A
                      </span>
                    ) : (
                      <span className="status-pending">
                        <AlertTriangle size={14} /> 2026 Unavailable • Latest: {actualBaselineYear}
                      </span>
                    )}
                  </strong>

                  <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    {baselineAssessment.cache_status && (
                      <span
                        className={`pill-tag ${
                          baselineAssessment.cache_status === "cached" ? "pill-teal" : "pill-cyan"
                        }`}
                      >
                        {baselineAssessment.cache_status === "cached"
                          ? "Cached Locally"
                          : baselineAssessment.cache_status === "needs_download"
                          ? "Needs Download"
                          : "Unavailable"}
                      </span>
                    )}
                    {onReassessBaseline && (
                      <button
                        type="button"
                        className="link-btn"
                        onClick={() => onReassessBaseline(true)}
                        disabled={Boolean(busyStep) || assessingBaseline}
                      >
                        Recheck
                      </button>
                    )}
                  </div>
                </div>

                {baselineAssessment.baseline_source && (
                  <p className="muted-sm" style={{ marginBottom: 6 }}>
                    {baselineAssessment.baseline_source}
                  </p>
                )}

                <div className="avail-meta-grid">
                  <span>
                    Polygon coverage:{" "}
                    <strong>
                      {baselineAssessment.polygon_coverage_pct ?? bQuality.valid_coverage_pct ?? 0}%
                    </strong>
                  </span>
                  <span>
                    Resolution:{" "}
                    <strong>
                      {baselineAssessment.spatial_resolution_m ?? bQuality.resolution_m ?? 10} m
                    </strong>
                  </span>
                  {(baselineAssessment.cloud_cover_pct ?? bQuality.cloud_cover_pct) !== null &&
                    (baselineAssessment.cloud_cover_pct ?? bQuality.cloud_cover_pct) !== undefined && (
                      <span>
                        Scene cloud:{" "}
                        <strong>
                          {baselineAssessment.cloud_cover_pct ?? bQuality.cloud_cover_pct}%
                        </strong>
                      </span>
                    )}
                  <span>
                    Scenes / Tiles:{" "}
                    <strong>
                      {baselineAssessment.scenes_selected ?? baselineAssessment.scenes_found ?? "Archive"}
                      {baselineAssessment.tiles_count > 1 ? ` (${baselineAssessment.tiles_count} tiles)` : ""}
                    </strong>
                  </span>
                </div>

                {(baselineAssessment.observation_dates?.length > 0 ||
                  bQuality.observation_dates?.length > 0) && (
                  <p className="muted-sm" style={{ marginTop: 6, fontSize: "0.74rem" }}>
                    Observation date(s):{" "}
                    {(baselineAssessment.observation_dates || bQuality.observation_dates)
                      .slice(0, 6)
                      .join(", ")}
                  </p>
                )}

                {baselineAssessment.timings && (
                  <div className="avail-timings-strip">
                    <span>Total check: {baselineAssessment.timings.total_s ?? 0}s</span>
                    {baselineAssessment.timings.cache_lookup_s !== undefined && (
                      <span>Cache: {baselineAssessment.timings.cache_lookup_s}s</span>
                    )}
                    {baselineAssessment.timings.sentinel2_catalogue_s > 0 && (
                      <span>S2 STAC: {baselineAssessment.timings.sentinel2_catalogue_s}s</span>
                    )}
                    {baselineAssessment.timings.copernicus_catalogue_s > 0 && (
                      <span>CDSE: {baselineAssessment.timings.copernicus_catalogue_s}s</span>
                    )}
                  </div>
                )}

                {baselineAssessment.provider_notes?.length > 0 && (
                  <p className="muted-sm" style={{ marginTop: 6, fontSize: "0.72rem" }}>
                    {baselineAssessment.provider_notes.join(" ")}
                  </p>
                )}

                {bQuality.limitations?.length > 0 && (
                  <p className="muted-sm" style={{ marginTop: 5, fontSize: "0.73rem", color: "#fbbf24" }}>
                    <strong>Data Notice:</strong> {bQuality.limitations.join(" ")}
                  </p>
                )}

                {!(baselineAssessment.is_2026_available || bQuality.is_2026_validated) &&
                  (baselineAssessment.fallback_reason || bQuality.fallback_reason) && (
                    <p className="muted-sm" style={{ marginTop: 5, fontSize: "0.73rem" }}>
                      <strong>Why 2026 was not substituted:</strong>{" "}
                      {baselineAssessment.fallback_reason || bQuality.fallback_reason}
                    </p>
                  )}

                {baselineAssessment.requires_user_confirmation && baselineAssessment.available !== false && (
                  <label className="fallback-confirm-label">
                    <input
                      type="checkbox"
                      checked={Boolean(fallbackConfirmed)}
                      onChange={(e) => onChangeFallbackConfirmed?.(e.target.checked)}
                    />
                    <span>
                      Confirm simulation using verified <strong>{actualBaselineYear}</strong>{" "}
                      observation ({baselineAssessment.baseline_source}) instead of 2026.
                    </span>
                  </label>
                )}

                {baselineAssessment.cache_status === "needs_download" &&
                  baselineAssessment.available !== false &&
                  onPrepareBaselineRaster && (
                    <MotionButton
                      variant="secondary"
                      size="sm"
                      className="btn-full"
                      style={{ marginTop: 8 }}
                      disabled={preparingRaster || Boolean(activeJob?.is_active)}
                      onClick={onPrepareBaselineRaster}
                    >
                      {preparingRaster
                        ? "6–7. Downloading & Validating Bands..."
                        : "6–7. Download & Preview Baseline Now (Optional)"}
                    </MotionButton>
                  )}
              </div>
            ) : null}

            {onRunHistoricalAnalysis && (
              <MotionButton
                variant="secondary"
                size="sm"
                className="btn-full"
                disabled={Boolean(busyStep) || assessingBaseline}
                onClick={onRunHistoricalAnalysis}
              >
                <Clock size={14} />
                Analyze Historical Observations (2016–2026)
              </MotionButton>
            )}
          </>
        )}
      </section>

      {/* 2. Future Target Year Selection & Run Urban Growth Simulation */}
      <section className="saas-card">
        <div className="card-head-row">
          <div className="title-with-icon">
            <Calendar size={16} className="accent-cyan" />
            <h3>Future Simulation Setup</h3>
          </div>
          <span className="pill-tag pill-cyan">Scenario Engine</span>
        </div>

        <label className="field-label" style={{ marginTop: 10 }}>
          Future Target Year (Select Exactly One)
          <select
            aria-label="Future Target Year"
            value={effectiveYear}
            onChange={(e) => onChangeYear(Number(e.target.value))}
            className="select-lg"
            disabled={Boolean(busyStep)}
          >
            {validTargetYears.map((yr) => {
              const h = actualBaselineYear ? yr - actualBaselineYear : null;
              return (
                <option key={yr} value={yr}>
                  {yr} — Simulated Future Scenario{h !== null ? ` (+${h} yrs from ${actualBaselineYear})` : ""}
                </option>
              );
            })}
          </select>
        </label>

        <div className="horizon-pill">
          <strong>Forecast Horizon:</strong>{" "}
          {horizonFromBaseline !== null
            ? `+${horizonFromBaseline} years from validated ${actualBaselineYear} baseline (exploratory GIS simulation)`
            : "Horizon calculated automatically from verified baseline observation year"}
        </div>

        <label className="field-label" style={{ marginTop: 12 }}>
          Growth Assumption Scenario
          <select
            aria-label="Growth Assumption"
            value={growthProfile}
            onChange={(e) => {
              const found = GROWTH_PROFILES.find((p) => p.key === e.target.value);
              onChangeGrowthProfile(e.target.value);
              if (found) onChangeCustomRate(found.rate);
            }}
            className="text-input"
            disabled={Boolean(busyStep)}
          >
            {GROWTH_PROFILES.map((p) => (
              <option key={p.key} value={p.key}>
                {p.label}
              </option>
            ))}
          </select>
        </label>

        <button
          type="button"
          className="advanced-trigger"
          onClick={() => setShowAdvanced((v) => !v)}
        >
          <span className="title-with-icon">
            <Sliders size={14} className="accent-teal" />
            <span>GIS Suitability Weights &amp; Growth Rate</span>
          </span>
          <ChevronDown
            size={14}
            style={{
              transform: showAdvanced ? "rotate(180deg)" : "rotate(0deg)",
              transition: "transform 0.18s ease",
            }}
          />
        </button>

        <AnimatePresence>
          {showAdvanced && (
            <motion.div
              initial={{ opacity: 0, height: 0 }}
              animate={{ opacity: 1, height: "auto" }}
              exit={{ opacity: 0, height: 0 }}
              transition={{ duration: 0.2, ease: PAGE_EASE }}
              className="advanced-box"
            >
              <label className="field-label" style={{ marginBottom: 8 }}>
                Annual Urban Growth Rate (%/yr)
                <input
                  type="number"
                  min="0.1"
                  max="15"
                  step="0.1"
                  value={customRate}
                  onChange={(e) => onChangeCustomRate(Number(e.target.value))}
                  className="text-input"
                />
              </label>

              <div className="slider-head">
                <span>Road Proximity</span>
                <strong>{pct(weights.road_proximity)}%</strong>
              </div>
              <input
                type="range"
                min="0"
                max="1"
                step="0.05"
                value={weights.road_proximity}
                onChange={(e) =>
                  onChangeWeights({ ...weights, road_proximity: Number(e.target.value) })
                }
              />

              <div className="slider-head">
                <span>Existing Urban Proximity</span>
                <strong>{pct(weights.urban_proximity)}%</strong>
              </div>
              <input
                type="range"
                min="0"
                max="1"
                step="0.05"
                value={weights.urban_proximity}
                onChange={(e) =>
                  onChangeWeights({ ...weights, urban_proximity: Number(e.target.value) })
                }
              />

              <div className="slider-head">
                <span>Land-Cover Suitability</span>
                <strong>{pct(weights.landcover_suitability)}%</strong>
              </div>
              <input
                type="range"
                min="0"
                max="1"
                step="0.05"
                value={weights.landcover_suitability}
                onChange={(e) =>
                  onChangeWeights({ ...weights, landcover_suitability: Number(e.target.value) })
                }
              />

              <div className="slider-head">
                <span>Terrain Slope (DEM)</span>
                <strong>{pct(weights.terrain_slope)}%</strong>
              </div>
              <input
                type="range"
                min="0"
                max="1"
                step="0.05"
                value={weights.terrain_slope}
                onChange={(e) =>
                  onChangeWeights({ ...weights, terrain_slope: Number(e.target.value) })
                }
              />

              <label className="field-label" style={{ marginTop: 6 }}>
                Protected Water Buffer (m)
                <input
                  type="number"
                  min="0"
                  max="300"
                  step="10"
                  value={weights.water_buffer_m}
                  onChange={(e) =>
                    onChangeWeights({ ...weights, water_buffer_m: Number(e.target.value) })
                  }
                  className="text-input"
                />
              </label>
            </motion.div>
          )}
        </AnimatePresence>

        <MotionButton
          variant="accent"
          size="lg"
          className="btn-full"
          disabled={
            !confirmedAoi ||
            submittingJob ||
            Boolean(activeJob?.is_active) ||
            busyStep === "aoi" ||
            (baselineAssessment && baselineAssessment.available === false) ||
            (Boolean(baselineAssessment?.requires_user_confirmation) && !fallbackConfirmed)
          }
          onClick={() => onRunPrediction(effectiveYear)}
        >
          <Play size={16} />
          {submittingJob
            ? "Queuing Simulation Job..."
            : activeJob?.is_active
            ? `${activeJob.stage?.replaceAll("_", " ")} (${activeJob.progress_pct}%)`
            : "Run Urban Growth Simulation"}
        </MotionButton>

        <div style={{ marginTop: 10 }}>
          <GisProgressBanner
            active={submittingJob || Boolean(activeJob?.is_active)}
            label={`Executing ${effectiveYear} Urban Growth Simulation`}
            activeStep={progressStep}
            jobStatus={activeJob}
            onCancel={onCancelJob}
            onRetry={onRetryJob}
          />
        </div>
      </section>
    </div>
  );
}
