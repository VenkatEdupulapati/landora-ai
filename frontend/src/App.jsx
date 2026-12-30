import { useCallback, useEffect, useRef, useState } from "react";
import { AnimatePresence, motion, MotionConfig } from "framer-motion";
import { Menu, Moon, Sun } from "lucide-react";
import GlobeLanding from "./components/GlobeLanding.jsx";
import LocationSearch from "./components/LocationSearch.jsx";
import MapView from "./components/MapView.jsx";
import PredictionControls, { FUTURE_TARGET_YEARS } from "./components/PredictionControls.jsx";
import PredictionResults from "./components/PredictionResults.jsx";
import Sidebar, { NAV_ITEMS } from "./components/Sidebar.jsx";
import { AnimatedModal, GisProgressBanner, PageTransition, ToastViewport } from "./components/ui/MotionPrimitives.jsx";
import {
  analyzeHistoricalTimeline,
  apiUrl,
  assessAoiBaseline,
  cancelPredictionJob,
  createPolygonAoi,
  createPredictionJob,
  fetchAvailabilityJobStatus,
  fetchHealth,
  fetchPredictionJobResult,
  fetchPredictionJobStatus,
  fetchPredictionYears,
  fetchVectorLayer,
  fetchWorkspaceOverview,
  retryPredictionJob,
  startAvailabilityJob,
} from "./services/api.js";
import AnalyticsInsightsView from "./views/AnalyticsInsightsView.jsx";
import DataSourcesView from "./views/DataSourcesView.jsx";
import HistoricalAnalysisView from "./views/HistoricalAnalysisView.jsx";
import LandUseComparisonView from "./views/LandUseComparisonView.jsx";
import ReportsView from "./views/ReportsView.jsx";
import SettingsView from "./views/SettingsView.jsx";

const DEFAULT_WEIGHTS = {
  road_proximity: 0.35,
  urban_proximity: 0.30,
  landcover_suitability: 0.20,
  terrain_slope: 0.15,
  water_buffer_m: 50,
  max_slope_deg: 25,
};

function readStorage(key, fallback) {
  try {
    const raw = window.localStorage.getItem(key);
    return raw ? JSON.parse(raw) : fallback;
  } catch {
    return fallback;
  }
}

export default function App() {
  const [theme, setTheme] = useState(() => readStorage("aig12_theme", "dark"));
  const [defaultBasemap, setDefaultBasemap] = useState(() =>
    readStorage("aig12_basemap_v2", "satellite")
  );
  const [defaultOpacity, setDefaultOpacity] = useState(() =>
    readStorage("aig12_opacity", 0.82)
  );
  const [weights, setWeights] = useState(() => readStorage("aig12_weights", DEFAULT_WEIGHTS));
  const [growthProfile, setGrowthProfile] = useState(() =>
    readStorage("aig12_profile", "moderate")
  );
  const [customRate, setCustomRate] = useState(() => readStorage("aig12_rate", 2.0));

  // Globe-first entry point
  const [activeView, setActiveView] = useState("globe");
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);

  const [health, setHealth] = useState(null);
  const [overview, setOverview] = useState(null);
  const [yearOptions, setYearOptions] = useState(
    FUTURE_TARGET_YEARS.map((y) => ({ year: y, label: `${y}` }))
  );
  const [selectedYear, setSelectedYear] = useState(2031);

  const [selectedGlobeLocation, setSelectedGlobeLocation] = useState(null);
  const [searchedLocation, setSearchedLocation] = useState(null);
  const [focusTarget, setFocusTarget] = useState(null);
  const [draftPolygon, setDraftPolygon] = useState(null);
  const [confirmedAoi, setConfirmedAoi] = useState(null);

  const [baselineAssessment, setBaselineAssessment] = useState(null);
  const [assessingBaseline, setAssessingBaseline] = useState(false);
  const [availabilityJob, setAvailabilityJob] = useState(null);
  const [fallbackConfirmed, setFallbackConfirmed] = useState(false);
  const availPollTokenRef = useRef(0);
  const [historicalData, setHistoricalData] = useState(null);

  const [isDrawing, setIsDrawing] = useState(false);
  const [isEditing, setIsEditing] = useState(false);
  const [clearDraftSignal, setClearDraftSignal] = useState(0);

  const [prediction, setPrediction] = useState(null);
  const [mapLayerMode, setMapLayerMode] = useState("predicted");
  const [vectors, setVectors] = useState({ roads: null, water: null });
  const [showVectors, setShowVectors] = useState({ roads: false, water: true });

  const [busyStep, setBusyStep] = useState("");
  const [progressStep, setProgressStep] = useState(0);
  const [activeJob, setActiveJob] = useState(null);
  const [submittingJob, setSubmittingJob] = useState(false);
  const activeJobIdRef = useRef(null);
  useEffect(() => {
    activeJobIdRef.current = activeJob?.job_id || null;
  }, [activeJob?.job_id]);
  const [errorMsg, setErrorMsg] = useState("");
  const [toasts, setToasts] = useState([]);

  const [quickReportOpen, setQuickReportOpen] = useState(false);
  const [quickReportText, setQuickReportText] = useState("");
  const toastTimerRef = useRef({});

  const addToast = useCallback((type, message, title = "") => {
    const id = `${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
    setToasts((prev) => [...prev.slice(-3), { id, type, title, message }]);
    toastTimerRef.current[id] = setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
      delete toastTimerRef.current[id];
    }, 4200);
  }, []);

  const dismissToast = useCallback((id) => {
    if (toastTimerRef.current[id]) {
      clearTimeout(toastTimerRef.current[id]);
      delete toastTimerRef.current[id];
    }
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    try {
      window.localStorage.setItem("aig12_theme", JSON.stringify(theme));
    } catch {
      // ignore storage errors
    }
  }, [theme]);

  useEffect(() => {
    try {
      window.localStorage.setItem("aig12_basemap_v2", JSON.stringify(defaultBasemap));
      window.localStorage.setItem("aig12_opacity", JSON.stringify(defaultOpacity));
      window.localStorage.setItem("aig12_weights", JSON.stringify(weights));
      window.localStorage.setItem("aig12_profile", JSON.stringify(growthProfile));
      window.localStorage.setItem("aig12_rate", JSON.stringify(customRate));
    } catch {
      // ignore storage errors
    }
  }, [defaultBasemap, defaultOpacity, weights, growthProfile, customRate]);

  const loadWorkspaceOverview = useCallback(async () => {
    try {
      const data = await fetchWorkspaceOverview(15);
      setOverview(data);
    } catch {
      // non-blocking
    }
  }, []);

  useEffect(() => {
    fetchHealth()
      .then(setHealth)
      .catch((err) => setErrorMsg(`Backend unreachable: ${err.message}`));
    fetchPredictionYears(2026)
      .then((res) => {
        if (Array.isArray(res?.years) && res.years.length) {
          setYearOptions(res.years);
        }
      })
      .catch(() => {});
    loadWorkspaceOverview();
  }, [loadWorkspaceOverview]);

  // Restore any in-flight background job across page reloads seamlessly.
  useEffect(() => {
    const saved = readStorage("aig12_active_job_v1", null);
    if (!saved?.jobId) return;
    if (saved.aoi && !confirmedAoi) {
      setConfirmedAoi(saved.aoi);
    }
    if (saved.targetYear) {
      setSelectedYear(saved.targetYear);
    }
    setActiveView("simulation");
    fetchPredictionJobStatus(saved.jobId)
      .then((job) => {
        setActiveJob(job);
        if (!job.is_active && job.status !== "completed") {
          window.localStorage.removeItem("aig12_active_job_v1");
        }
      })
      .catch(() => {
        window.localStorage.removeItem("aig12_active_job_v1");
      });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Poll active background GIS job without blocking UI navigation or dropping completed result on state flip.
  useEffect(() => {
    if (!activeJob?.job_id || !activeJob?.is_active) return undefined;

    let unmountedOrSuperseded = false;
    const jobId = activeJob.job_id;
    let timer = null;

    const pollOnce = async () => {
      try {
        const st = await fetchPredictionJobStatus(jobId);
        if (unmountedOrSuperseded || activeJobIdRef.current !== jobId) return;

        if (st.status === "completed") {
          if (timer) {
            clearInterval(timer);
            timer = null;
          }
          try {
            window.localStorage.removeItem("aig12_active_job_v1");
          } catch {
            // ignore storage errors
          }
          const jobResult = await fetchPredictionJobResult(jobId);
          if (activeJobIdRef.current !== jobId) return;

          const pred = jobResult.prediction;
          if (pred) {
            setPrediction(pred);
            setConfirmedAoi(pred.aoi);
            setMapLayerMode("predicted");
            if (pred.baseline_quality) {
              setBaselineAssessment((prev) => ({
                ...(prev || {}),
                baseline_year: pred.baseline_year,
                baseline_source: pred.baseline_source,
                baseline_quality: pred.baseline_quality,
              }));
            }
            if (showVectors.water) {
              fetchVectorLayer(pred.aoi.aoi_id, "water")
                .then((fc) => setVectors((prev) => ({ ...prev, water: fc })))
                .catch(() => {});
            }
            if (showVectors.roads) {
              fetchVectorLayer(pred.aoi.aoi_id, "roads")
                .then((fc) => setVectors((prev) => ({ ...prev, roads: fc })))
                .catch(() => {});
            }
            const cacheBadge = jobResult.cache_hit ? " [Cached Hit]" : "";
            const totalS = jobResult.timings?.total_s ? ` in ${jobResult.timings.total_s}s` : "";
            addToast(
              "success",
              `Simulated ${pred.year} urban expansion inside ${pred.aoi.area_km2} km²${totalS}${cacheBadge}.`
            );
          }
          if (jobResult.historical) {
            setHistoricalData(jobResult.historical);
          }
          setActiveJob(st);
          loadWorkspaceOverview();
        } else if (st.status === "failed" || st.status === "cancelled") {
          if (timer) {
            clearInterval(timer);
            timer = null;
          }
          try {
            window.localStorage.removeItem("aig12_active_job_v1");
          } catch {
            // ignore storage errors
          }
          setActiveJob(st);
          if (st.error) {
            setErrorMsg(st.error);
            addToast("error", st.error);
          }
        } else {
          setActiveJob(st);
        }
      } catch (err) {
        if (!unmountedOrSuperseded && activeJobIdRef.current === jobId) {
          addToast("error", `Lost connection while checking job status: ${err.message}`);
        }
      }
    };

    timer = setInterval(pollOnce, 900);
    pollOnce();
    return () => {
      unmountedOrSuperseded = true;
      if (timer) clearInterval(timer);
    };
  }, [activeJob?.job_id, activeJob?.is_active, addToast, loadWorkspaceOverview, showVectors.roads, showVectors.water]);

  function resetAnalysisForNewArea() {
    availPollTokenRef.current += 1;
    setPrediction(null);
    setBaselineAssessment(null);
    setAvailabilityJob(null);
    setFallbackConfirmed(false);
    setAssessingBaseline(false);
    setHistoricalData(null);
    setVectors({ roads: null, water: null });
    setActiveJob(null);
    try {
      window.localStorage.removeItem("aig12_active_job_v1");
    } catch {
      // ignore storage errors
    }
    setErrorMsg("");
  }

  async function runBaselineAssessment(aoiId, forceRefresh = false) {
    if (!aoiId) return null;
    const token = availPollTokenRef.current + 1;
    availPollTokenRef.current = token;
    try {
      setAssessingBaseline(true);
      setFallbackConfirmed(false);
      setErrorMsg("");
      const initialJob = await startAvailabilityJob(aoiId, { force_refresh: Boolean(forceRefresh) });
      if (availPollTokenRef.current !== token) return null;
      setAvailabilityJob(initialJob);

      const startedMs = Date.now();
      let current = initialJob;
      while (!current.is_terminal && Date.now() - startedMs < 90000) {
        await new Promise((resolve) => setTimeout(resolve, 220));
        if (availPollTokenRef.current !== token) return null;
        current = await fetchAvailabilityJobStatus(aoiId, initialJob.job_id);
        if (availPollTokenRef.current !== token) return null;
        setAvailabilityJob(current);
      }

      if (current.status === "failed") {
        throw new Error(current.error || current.message || "Catalogue availability check failed.");
      }
      const res = current.result;
      if (!res) {
        throw new Error("Availability check timed out before catalogue metadata returned.");
      }

      setBaselineAssessment(res);
      setFallbackConfirmed(!res.requires_user_confirmation);
      loadWorkspaceOverview();

      if (res.is_2026_available) {
        const cacheLabel = res.cache_status === "cached" ? "cached locally" : "metadata ready";
        addToast(
          "success",
          `2026 Sentinel-2 L2A verified (${res.polygon_coverage_pct}% coverage, ${cacheLabel}) in ${res.timings?.total_s ?? 0}s.`
        );
      } else if (res.available) {
        addToast(
          "info",
          `2026 Sentinel-2 unavailable (${res.fallback_reason}). Latest verified fallback: ${res.baseline_year} — please confirm before running.`
        );
      } else {
        addToast("error", `No suitable land-cover observation found (${res.fallback_reason || "missing imagery"}).`);
      }
      return res;
    } catch (err) {
      if (availPollTokenRef.current !== token) return null;
      setErrorMsg(`Baseline availability check failed: ${err.message}`);
      addToast("error", `Baseline availability check failed: ${err.message}`);
      return null;
    } finally {
      if (availPollTokenRef.current === token) {
        setAssessingBaseline(false);
      }
    }
  }

  async function handlePrepareBaselineRaster() {
    if (!confirmedAoi) return;
    try {
      setBusyStep("raster");
      setErrorMsg("");
      const assessment = await assessAoiBaseline(confirmedAoi.aoi_id, {
        include_dem: true,
        include_buildings: true,
        force_refresh: false,
      });
      setBaselineAssessment((prev) => ({
        ...(prev || {}),
        baseline_year: assessment.baseline_year,
        baseline_source: assessment.baseline_source,
        baseline_quality: assessment.baseline_quality,
        cache_status: "cached",
        raster_ready: true,
        available: true,
        is_2026_available: assessment.baseline_year === 2026,
        requires_user_confirmation:
          assessment.baseline_year !== 2026 && !(prev && prev.is_2026_available),
        observation_dates: assessment.baseline_quality?.observation_dates || [],
        cloud_cover_pct: assessment.baseline_quality?.cloud_cover_pct ?? null,
        polygon_coverage_pct: assessment.baseline_quality?.valid_coverage_pct ?? 100,
      }));
      loadWorkspaceOverview();
      addToast(
        "success",
        `Prepared ${assessment.baseline_year} baseline raster inside local cache (${assessment.baseline_quality?.valid_coverage_pct ?? 100}% coverage).`
      );
    } catch (err) {
      setErrorMsg(`Baseline raster preparation failed: ${err.message}`);
      addToast("error", `Baseline raster preparation failed: ${err.message}`);
    } finally {
      setBusyStep("");
    }
  }

  function handleGlobeSelectArea(loc) {
    setSelectedGlobeLocation(loc);
    setSearchedLocation(loc);
    setFocusTarget({ lat: loc.lat, lon: loc.lon, zoom: 13, ts: Date.now() });
    setConfirmedAoi(null);
    setDraftPolygon(null);
    setIsDrawing(false);
    setIsEditing(false);
    resetAnalysisForNewArea();
    setActiveView("map");
    addToast("info", `Centered satellite map on ${loc.name}. Click Draw Polygon to define your boundary.`);
  }

  function handleMoveToSearchedLocation(loc) {
    setSearchedLocation(loc);
    setSelectedGlobeLocation(loc);
    setFocusTarget({ lat: loc.lat, lon: loc.lon, zoom: 13, ts: Date.now() });
    setErrorMsg("");
    addToast("info", `Centered map on ${loc.name}. Draw your custom study polygon.`);
  }

  async function handleConfirmPolygon() {
    if (!draftPolygon?.geojson) return;
    try {
      setBusyStep("aoi");
      setErrorMsg("");
      setIsEditing(false);
      setIsDrawing(false);
      const areaLabel = searchedLocation?.name
        ? `${searchedLocation.name} (Custom Polygon)`
        : "Custom Selected Polygon";
      const created = await createPolygonAoi({
        name: areaLabel,
        polygon_geojson: draftPolygon.geojson,
      });
      setConfirmedAoi(created);
      setDraftPolygon(null);
      resetAnalysisForNewArea();
      loadWorkspaceOverview();
      setActiveView("simulation");
      setBusyStep("");
      addToast(
        "success",
        `Polygon confirmed (${created.area_km2} km², EPSG:${created.utm_epsg}). Checking cached & STAC availability...`
      );
      runBaselineAssessment(created.aoi_id, false);
    } catch (err) {
      setErrorMsg(err.message);
      addToast("error", err.message);
      setBusyStep("");
    }
  }

  function handleDeleteDraftPolygon() {
    setDraftPolygon(null);
    setIsEditing(false);
    setIsDrawing(false);
    setClearDraftSignal((n) => n + 1);
    addToast("info", "Cleared draft polygon. Draw a new boundary whenever ready.");
  }

  async function handleRunHistoricalAnalysis() {
    if (!confirmedAoi) {
      addToast("error", "Confirm a custom polygon area first.");
      return;
    }
    try {
      setBusyStep("historical");
      setErrorMsg("");
      const hist = await analyzeHistoricalTimeline(confirmedAoi.aoi_id);
      setHistoricalData(hist);
      setActiveView("historical");
      addToast(
        "success",
        `Analyzed ${hist.timeline?.length || 0} historical land-cover observations (2016–2026).`
      );
    } catch (err) {
      setErrorMsg(`Historical analysis failed: ${err.message}`);
      addToast("error", `Historical analysis failed: ${err.message}`);
    } finally {
      setBusyStep("");
    }
  }

  async function handleRunPrediction(targetYearArg, forceRefresh = false) {
    const yearToRun = Number(targetYearArg || selectedYear);
    if (!confirmedAoi) {
      setErrorMsg("Draw and confirm a custom polygon boundary before running simulation.");
      addToast("error", "Confirm a custom polygon area first.");
      return;
    }
    if (baselineAssessment && baselineAssessment.available === false) {
      setErrorMsg("No verified satellite or archive land-cover dataset covers this polygon.");
      addToast("error", "Cannot run simulation: no land-cover coverage available.");
      return;
    }
    if (baselineAssessment?.requires_user_confirmation && !fallbackConfirmed) {
      setErrorMsg(
        `2026 Sentinel-2 is unavailable here; confirm using verified ${baselineAssessment.baseline_year} archive before running.`
      );
      addToast(
        "error",
        `Please confirm using the verified ${baselineAssessment.baseline_year} observation first.`
      );
      return;
    }
    try {
      setSubmittingJob(true);
      setErrorMsg("");
      const job = await createPredictionJob({
        name: confirmedAoi.name,
        polygon_geojson: confirmedAoi.geojson,
        aoi_id: confirmedAoi.aoi_id,
        year: yearToRun,
        growth_profile: growthProfile,
        annual_growth_rate_pct: Number(customRate),
        weights,
        force_refresh: Boolean(forceRefresh),
      });
      setActiveJob(job);
      try {
        window.localStorage.setItem(
          "aig12_active_job_v1",
          JSON.stringify({
            jobId: job.job_id,
            aoi: confirmedAoi,
            targetYear: yearToRun,
          })
        );
      } catch {
        // ignore storage errors
      }
      addToast("info", `Queued ${yearToRun} GIS simulation job (${job.job_id}). You can freely browse tabs while it runs.`);
    } catch (err) {
      setErrorMsg(err.message);
      addToast("error", err.message);
    } finally {
      setSubmittingJob(false);
    }
  }

  async function handleCancelJob(jobId) {
    try {
      const updated = await cancelPredictionJob(jobId);
      setActiveJob(updated);
      try {
        window.localStorage.removeItem("aig12_active_job_v1");
      } catch {
        // ignore storage errors
      }
      addToast("info", "Background simulation cancellation requested.");
    } catch (err) {
      addToast("error", err.message);
    }
  }

  async function handleRetryJob(jobId) {
    try {
      const updated = await retryPredictionJob(jobId);
      setActiveJob(updated);
      setErrorMsg("");
      try {
        window.localStorage.setItem(
          "aig12_active_job_v1",
          JSON.stringify({
            jobId: updated.job_id,
            aoi: confirmedAoi,
            targetYear: updated.target_year || selectedYear,
          })
        );
      } catch {
        // ignore storage errors
      }
      addToast("info", `Re-queued job ${updated.job_id}.`);
    } catch (err) {
      addToast("error", err.message);
    }
  }

  async function handleToggleVector(layer) {
    const nextVal = !showVectors[layer];
    setShowVectors((prev) => ({ ...prev, [layer]: nextVal }));
    if (nextVal && confirmedAoi && !vectors[layer]) {
      try {
        const fc = await fetchVectorLayer(confirmedAoi.aoi_id, layer);
        setVectors((prev) => ({ ...prev, [layer]: fc }));
      } catch (err) {
        addToast("error", `Could not load ${layer}: ${err.message}`);
      }
    }
  }

  async function handleOpenQuickReport() {
    if (!confirmedAoi) return;
    try {
      const res = await fetch(apiUrl(`/api/aoi/${confirmedAoi.aoi_id}/report?format=markdown`));
      const text = await res.text();
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      setQuickReportText(text);
      setQuickReportOpen(true);
    } catch (err) {
      addToast("error", `Report preview unavailable: ${err.message}`);
    }
  }

  function handleResetDefaults() {
    setTheme("dark");
    setDefaultBasemap("satellite");
    setDefaultOpacity(0.82);
    setWeights(DEFAULT_WEIGHTS);
    setGrowthProfile("moderate");
    setCustomRate(2.0);
    addToast("info", "Restored default GIS weights and display settings.");
  }

  const currentNav = NAV_ITEMS.find((n) => n.id === activeView) || NAV_ITEMS[0];

  // Full-screen 3D Globe Entry Experience
  if (activeView === "globe") {
    return (
      <MotionConfig reducedMotion="user">
        <div className="app-globe-root" data-theme={theme}>
          <GlobeLanding
            selectedLocation={selectedGlobeLocation}
            onSelectLocation={setSelectedGlobeLocation}
            onConfirmSelectArea={handleGlobeSelectArea}
            onOpenNavDrawer={() => setMobileNavOpen(true)}
            health={health}
          />

          <Sidebar
            activeView={activeView}
            onSelectView={(v) => setActiveView(v)}
            collapsed={false}
            onToggleCollapse={() => {}}
            mobileOpen={mobileNavOpen}
            onCloseMobile={() => setMobileNavOpen(false)}
            theme={theme}
            onToggleTheme={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
            health={health}
            confirmedAoi={confirmedAoi}
            mobileOnly={true}
          />

          <ToastViewport toasts={toasts} onDismiss={dismissToast} />
        </div>
      </MotionConfig>
    );
  }

  return (
    <MotionConfig reducedMotion="user">
      <div className="app-frame" data-theme={theme}>
        <Sidebar
          activeView={activeView}
          onSelectView={setActiveView}
          collapsed={sidebarCollapsed}
          onToggleCollapse={() => setSidebarCollapsed((c) => !c)}
          mobileOpen={mobileNavOpen}
          onCloseMobile={() => setMobileNavOpen(false)}
          theme={theme}
          onToggleTheme={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
          health={health}
          confirmedAoi={confirmedAoi}
        />

        <div className="app-main">
          <header className="saas-topbar">
            <div className="topbar-left">
              <button
                type="button"
                className="icon-btn mobile-menu-btn"
                onClick={() => setMobileNavOpen(true)}
                aria-label="Open menu"
              >
                <Menu size={19} />
              </button>
              <div>
                <h1 className="page-title">{currentNav.label}</h1>
                <p className="page-subtitle">
                  Landora Ai • Global Urban Growth &amp; Land Intelligence
                  {confirmedAoi ? ` — ${confirmedAoi.name} (${confirmedAoi.area_km2} km²)` : ""}
                </p>
              </div>
            </div>

            <div className="topbar-actions">
              {confirmedAoi && (
                <span className="pill-tag pill-teal topbar-aoi-pill">
                  EPSG:{confirmedAoi.utm_epsg} • {confirmedAoi.area_km2} km²
                </span>
              )}
              <button
                type="button"
                className="icon-btn"
                onClick={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
                title="Switch Light / Dark theme"
                aria-label="Switch Light / Dark theme"
              >
                {theme === "dark" ? <Sun size={17} /> : <Moon size={17} />}
              </button>
            </div>
          </header>

          <AnimatePresence>
            {errorMsg && (
              <motion.div
                initial={{ opacity: 0, y: -8 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -8 }}
                className="global-error-bar"
                role="alert"
              >
                <span>{errorMsg}</span>
                <button type="button" onClick={() => setErrorMsg("")} className="link-btn">
                  Dismiss
                </button>
              </motion.div>
            )}
          </AnimatePresence>

          {activeJob && activeView !== "simulation" && (
            <div className="global-job-bar">
              <div style={{ flex: 1, minWidth: 260 }}>
                <GisProgressBanner
                  active={Boolean(activeJob.is_active)}
                  jobStatus={activeJob}
                  onCancel={handleCancelJob}
                  onRetry={handleRetryJob}
                />
              </div>
              <button
                type="button"
                className="mini-action-btn mini-action-accent"
                onClick={() => setActiveView("simulation")}
              >
                View Simulation Tab
              </button>
            </div>
          )}

          <main className="app-content">
            <PageTransition pageKey={activeView}>
              {activeView === "map" && (
                <div className="studio-grid">
                  <div className="studio-side">
                    <LocationSearch
                      searchedLocation={searchedLocation}
                      onMoveToSearchedLocation={handleMoveToSearchedLocation}
                      onReturnToGlobe={() => setActiveView("globe")}
                      draftPolygon={draftPolygon}
                      confirmedAoi={confirmedAoi}
                      isDrawing={isDrawing}
                      isEditing={isEditing}
                      onStartDrawPolygon={() => {
                        setIsEditing(false);
                        setIsDrawing(true);
                      }}
                      onToggleEditPolygon={() => {
                        setIsDrawing(false);
                        setIsEditing((v) => !v);
                      }}
                      onDeleteDraftPolygon={handleDeleteDraftPolygon}
                      onConfirmPolygon={handleConfirmPolygon}
                      onProceedToAnalysis={() => setActiveView("simulation")}
                      busy={Boolean(busyStep)}
                    />
                  </div>
                  <div className="studio-map">
                    <MapView
                      focusTarget={focusTarget}
                      confirmedAoi={confirmedAoi}
                      prediction={prediction}
                      mapLayerMode={mapLayerMode}
                      onChangeMapLayerMode={setMapLayerMode}
                      isDrawing={isDrawing}
                      isEditing={isEditing}
                      draftPolygon={draftPolygon}
                      clearDraftSignal={clearDraftSignal}
                      onPolygonDraftChange={setDraftPolygon}
                      onDrawingStateChange={(patch) => {
                        if (typeof patch.isDrawing === "boolean") setIsDrawing(patch.isDrawing);
                        if (typeof patch.isEditing === "boolean") setIsEditing(patch.isEditing);
                      }}
                      showFloatingPolygonTools={true}
                      onStartDrawPolygon={() => {
                        setIsEditing(false);
                        setIsDrawing(true);
                      }}
                      onToggleEditPolygon={() => {
                        setIsDrawing(false);
                        setIsEditing((v) => !v);
                      }}
                      onDeleteDraftPolygon={handleDeleteDraftPolygon}
                      onConfirmPolygon={handleConfirmPolygon}
                      busy={Boolean(busyStep)}
                      vectors={vectors}
                      showVectors={showVectors}
                      onToggleVector={handleToggleVector}
                      defaultBasemap={defaultBasemap}
                      defaultOpacity={defaultOpacity}
                      minHeight={610}
                    />
                  </div>
                </div>
              )}

              {activeView === "simulation" && (
                <div className="view-stack">
                  <div className="studio-grid">
                    <div className="studio-side">
                      <PredictionControls
                        selectedYear={selectedYear}
                        onChangeYear={setSelectedYear}
                        growthProfile={growthProfile}
                        onChangeGrowthProfile={setGrowthProfile}
                        customRate={customRate}
                        onChangeCustomRate={setCustomRate}
                        weights={weights}
                        onChangeWeights={setWeights}
                        confirmedAoi={confirmedAoi}
                        baselineAssessment={baselineAssessment}
                        assessingBaseline={assessingBaseline}
                        availabilityJob={availabilityJob}
                        fallbackConfirmed={fallbackConfirmed}
                        onChangeFallbackConfirmed={setFallbackConfirmed}
                        onPrepareBaselineRaster={handlePrepareBaselineRaster}
                        preparingRaster={busyStep === "raster"}
                        onReassessBaseline={(force) =>
                          confirmedAoi && runBaselineAssessment(confirmedAoi.aoi_id, force)
                        }
                        onRunHistoricalAnalysis={handleRunHistoricalAnalysis}
                        onRunPrediction={handleRunPrediction}
                        onGoToAreaSelection={() => setActiveView("map")}
                        busyStep={busyStep}
                        progressStep={progressStep}
                        activeJob={activeJob}
                        submittingJob={submittingJob}
                        onCancelJob={handleCancelJob}
                        onRetryJob={handleRetryJob}
                      />
                    </div>
                    <div className="studio-map">
                      <MapView
                        focusTarget={focusTarget}
                        confirmedAoi={confirmedAoi}
                        baselineData={baselineAssessment}
                        prediction={prediction}
                        mapLayerMode={mapLayerMode}
                        onChangeMapLayerMode={setMapLayerMode}
                        vectors={vectors}
                        showVectors={showVectors}
                        onToggleVector={handleToggleVector}
                        defaultBasemap={defaultBasemap}
                        defaultOpacity={defaultOpacity}
                        minHeight={540}
                      />
                    </div>
                  </div>

                  <PredictionResults
                    prediction={prediction}
                    loading={submittingJob || Boolean(activeJob?.is_active)}
                    theme={theme}
                    onSelectSuitabilityMap={() => setMapLayerMode("suitability")}
                    onResetToMap={() => setActiveView("map")}
                    onOpenReportModal={handleOpenQuickReport}
                    onOpenAnalytics={() => setActiveView("analytics")}
                  />
                </div>
              )}

              {activeView === "analytics" && (
                <AnalyticsInsightsView
                  confirmedAoi={confirmedAoi}
                  prediction={prediction}
                  historicalData={historicalData}
                  baselineAssessment={baselineAssessment}
                  selectedYear={selectedYear}
                  onChangeSelectedYear={setSelectedYear}
                  onRunSimulationForYear={handleRunPrediction}
                  onRunHistoricalAnalysis={handleRunHistoricalAnalysis}
                  onNavigate={setActiveView}
                  onOpenSuitabilityOnMap={() => {
                    setMapLayerMode("suitability");
                    setActiveView("simulation");
                  }}
                  onToast={addToast}
                  activeJob={activeJob}
                  submittingJob={submittingJob}
                  theme={theme}
                />
              )}

              {activeView === "historical" && (
                <HistoricalAnalysisView
                  confirmedAoi={confirmedAoi}
                  theme={theme}
                  defaultBasemap={defaultBasemap}
                  defaultOpacity={defaultOpacity}
                  onNavigate={setActiveView}
                  onToast={addToast}
                  historicalData={historicalData}
                  onSetHistoricalData={setHistoricalData}
                />
              )}

              {activeView === "comparison" && (
                <LandUseComparisonView
                  confirmedAoi={confirmedAoi}
                  weights={weights}
                  theme={theme}
                  defaultBasemap={defaultBasemap}
                  defaultOpacity={defaultOpacity}
                  onNavigate={setActiveView}
                  onToast={addToast}
                />
              )}

              {activeView === "reports" && (
                <ReportsView
                  confirmedAoi={confirmedAoi}
                  prediction={prediction}
                  onNavigate={setActiveView}
                  onToast={addToast}
                />
              )}

              {activeView === "data-sources" && (
                <DataSourcesView
                  confirmedAoi={confirmedAoi}
                  overview={overview}
                  onRefreshOverview={loadWorkspaceOverview}
                  onNavigate={setActiveView}
                  onToast={addToast}
                />
              )}

              {activeView === "settings" && (
                <SettingsView
                  theme={theme}
                  onToggleTheme={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
                  defaultBasemap={defaultBasemap}
                  onChangeDefaultBasemap={setDefaultBasemap}
                  defaultOpacity={defaultOpacity}
                  onChangeDefaultOpacity={setDefaultOpacity}
                  weights={weights}
                  onChangeWeights={setWeights}
                  growthProfile={growthProfile}
                  onChangeGrowthProfile={setGrowthProfile}
                  customRate={customRate}
                  onChangeCustomRate={setCustomRate}
                  onResetDefaults={handleResetDefaults}
                  onToast={addToast}
                />
              )}
            </PageTransition>
          </main>
        </div>

        <AnimatedModal
          open={quickReportOpen}
          onClose={() => setQuickReportOpen(false)}
          title={confirmedAoi ? `Report Preview — ${confirmedAoi.name}` : "Report Preview"}
          subtitle="Live summary generated from real FastAPI GIS outputs"
          maxWidth={840}
        >
          <pre className="report-preview-pre">{quickReportText}</pre>
        </AnimatedModal>

        <ToastViewport toasts={toasts} onDismiss={dismissToast} />
      </div>
    </MotionConfig>
  );
}
