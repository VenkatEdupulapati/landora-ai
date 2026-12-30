const API_BASE = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/+$/, "");

function getClientSessionId() {
  try {
    let cid = window.localStorage.getItem("aig12_client_id");
    if (!cid) {
      cid = `c_${Math.random().toString(36).slice(2, 10)}${Date.now().toString(36)}`;
      window.localStorage.setItem("aig12_client_id", cid);
    }
    return cid;
  } catch {
    return "browser_session";
  }
}

async function requestJson(path, options = {}) {
  const response = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      "X-Client-ID": getClientSessionId(),
      ...(options.headers || {}),
    },
  });

  const contentType = response.headers.get("content-type") || "";
  const data = contentType.includes("application/json")
    ? await response.json()
    : await response.text();

  if (!response.ok) {
    const message =
      typeof data === "object" && data !== null && data.detail
        ? data.detail
        : `Request failed (${response.status})`;
    throw new Error(message);
  }
  return data;
}

export function apiUrl(path) {
  return `${API_BASE}${path}`;
}

export function fetchHealth() {
  return requestJson("/api/health");
}

export function searchLocations(query, limit = 6) {
  return requestJson(
    `/api/locations/search?q=${encodeURIComponent(query)}&limit=${limit}`
  );
}

export function reverseGeocodeLocation(lat, lon) {
  return requestJson(
    `/api/locations/reverse?lat=${encodeURIComponent(lat)}&lon=${encodeURIComponent(lon)}`
  );
}

export function createPolygonAoi(payload) {
  return requestJson("/api/aoi/polygon", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function assessAoiBaseline(aoiId, options = {}) {
  return requestJson(`/api/aoi/${encodeURIComponent(aoiId)}/assess-baseline`, {
    method: "POST",
    body: JSON.stringify({
      include_dem: true,
      include_buildings: true,
      force_refresh: false,
      ...options,
    }),
  });
}

export function checkAoiAvailability(aoiId, options = {}) {
  return requestJson(`/api/aoi/${encodeURIComponent(aoiId)}/check-availability`, {
    method: "POST",
    body: JSON.stringify({
      include_dem: true,
      include_buildings: true,
      force_refresh: false,
      ...options,
    }),
  });
}

export function startAvailabilityJob(aoiId, options = {}) {
  return requestJson(`/api/aoi/${encodeURIComponent(aoiId)}/check-availability/jobs`, {
    method: "POST",
    body: JSON.stringify({
      include_dem: true,
      include_buildings: true,
      force_refresh: false,
      ...options,
    }),
  });
}

export function fetchAvailabilityJobStatus(aoiId, jobId) {
  return requestJson(
    `/api/aoi/${encodeURIComponent(aoiId)}/check-availability/jobs/${encodeURIComponent(jobId)}`
  );
}

export function analyzeHistoricalTimeline(aoiId) {
  return requestJson(`/api/aoi/${encodeURIComponent(aoiId)}/historical/analyze`, {
    method: "POST",
  });
}

export function fetchAoiDatasets(aoiId, options = {}) {
  return requestJson(`/api/aoi/${encodeURIComponent(aoiId)}/fetch-data`, {
    method: "POST",
    body: JSON.stringify({
      include_dem: true,
      include_buildings: true,
      force_refresh: false,
      ...options,
    }),
  });
}

export function analyzeLanduse(aoiId) {
  return requestJson(`/api/aoi/${encodeURIComponent(aoiId)}/analyze-landuse`, {
    method: "POST",
  });
}

export function fetchVectorLayer(aoiId, layer, maxFeatures = 2500) {
  return requestJson(
    `/api/aoi/${encodeURIComponent(aoiId)}/vectors/${encodeURIComponent(layer)}?max_features=${maxFeatures}`
  );
}

export function fetchHistoricalTrend(aoiId) {
  return requestJson(`/api/aoi/${encodeURIComponent(aoiId)}/historical`);
}

export function runFutureSimulation(aoiId, payload) {
  return requestJson(`/api/aoi/${encodeURIComponent(aoiId)}/future-simulation`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchLatestFutureSimulation(aoiId) {
  return requestJson(`/api/aoi/${encodeURIComponent(aoiId)}/future-simulation/latest`);
}

export function compareFutureScenarios(aoiId, years = []) {
  const qs = years.length ? `?years=${encodeURIComponent(years.join(","))}` : "";
  return requestJson(`/api/aoi/${encodeURIComponent(aoiId)}/future-simulation/compare${qs}`);
}

export function fetchPredictionYears(baselineYear = 2026) {
  return requestJson(`/api/predict/years?baseline_year=${encodeURIComponent(baselineYear)}`);
}

export function runSingleYearPrediction(payload) {
  return requestJson("/api/predict", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchWorkspaceOverview(limit = 15) {
  return requestJson(`/api/workspace/overview?limit=${limit}`);
}

export function fetchAoiSymbols(aoiId, params = {}) {
  const sp = new URLSearchParams();
  if (params.zoom !== undefined) sp.set("zoom", String(params.zoom));
  if (params.year !== undefined && params.year !== null) sp.set("year", String(params.year));
  if (params.profile) sp.set("profile", params.profile);
  if (params.scenario) sp.set("scenario", params.scenario);
  if (params.view) sp.set("view", params.view);
  if (params.bbox) sp.set("bbox", params.bbox);
  return requestJson(`/api/aoi/${encodeURIComponent(aoiId)}/symbols?${sp.toString()}`);
}

export function fetchPointClassification(aoiId, params = {}) {
  const sp = new URLSearchParams();
  sp.set("lat", String(params.lat));
  sp.set("lon", String(params.lon));
  if (params.year !== undefined && params.year !== null) sp.set("year", String(params.year));
  if (params.profile) sp.set("profile", params.profile);
  if (params.scenario) sp.set("scenario", params.scenario);
  return requestJson(`/api/aoi/${encodeURIComponent(aoiId)}/pixel-info?${sp.toString()}`);
}

export function fetchAoiRasterGrid(aoiId, params = {}) {
  const sp = new URLSearchParams();
  if (params.year !== undefined && params.year !== null) sp.set("year", String(params.year));
  if (params.profile) sp.set("profile", params.profile);
  if (params.scenario) sp.set("scenario", params.scenario);
  return requestJson(`/api/aoi/${encodeURIComponent(aoiId)}/raster-grid?${sp.toString()}`);
}

export function createPredictionJob(payload) {
  return requestJson("/api/predictions/jobs", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchPredictionJobStatus(jobId) {
  return requestJson(`/api/predictions/jobs/${encodeURIComponent(jobId)}`);
}

export function fetchPredictionJobResult(jobId) {
  return requestJson(`/api/predictions/jobs/${encodeURIComponent(jobId)}/result`);
}

export function cancelPredictionJob(jobId) {
  return requestJson(`/api/predictions/jobs/${encodeURIComponent(jobId)}/cancel`, {
    method: "POST",
  });
}

export function retryPredictionJob(jobId) {
  return requestJson(`/api/predictions/jobs/${encodeURIComponent(jobId)}/retry`, {
    method: "POST",
  });
}

export function fetchClientJobs(limit = 15) {
  return requestJson(`/api/predictions/jobs?limit=${limit}`);
}
