# Phase 1 Project Audit Report — Landora Ai (Global Urban Growth & Land-Use Simulator)

**Audit Scope:** Full inspection of `frontend/`, `backend/`, `backend/services/`, `docker-compose.yml`, Dockerfiles, Nginx config, caching, database schema, background workers, and documentation.

---

## 1. Working Features (Verified)
- **3D Interactive Earth Landing (`GlobeLanding.jsx`):** CesiumJS 3D globe using free satellite imagery with OSM tile fallback (no Ion token), interactive mouse/touch navigation, coordinate click reverse-geocoding, global Nominatim location search (`/api/locations/search`), camera fly-to zoom, and transition into the 2D GIS workspace.
- **Interactive Polygon AOI & Satellite Map (`MapView.jsx`):** Leaflet + Geoman polygon drawing, vertex editing, deletion, redrawing, area preview, WGS84 GeoJSON confirmation (`/api/aoi/polygon`), and Web Mercator (`EPSG:3857`) Canvas colour-based raster visualization (`/api/aoi/{id}/raster-grid`) with hover patch highlighting, click pixel/patch inspection, `0–100%` opacity slider, category filter toggles, and swipe before/after comparison. Symbol markers are excluded from the map.
- **Fast Catalogue Availability Pipeline (`availability_service.py`):** 5-stage progressive check (`checking_cache` → `searching_sentinel2` → `searching_copernicus` → `validating_coverage` → `selecting_observations`) with TTL SQLite metadata cache (`catalogue_metadata_cache`), bounded STAC timeouts/retries, multi-tile union intersection, and honest fallback disclosure when 2026 observations are absent.
- **Core GIS Processing (`sentinel_baseline_service.py`, `data_fetcher.py`, `landuse_service.py`, `suitability_service.py`, `year_prediction_service.py`):** Dynamic local UTM projection (`EPSG:32601–32760`), Sentinel-2 L2A 2026 multi-seasonal cloud-masked composite (`10 m`), Impact Observatory (`2023`) & ESA WorldCover (`2021`) priors/fallbacks, clipped OSM Overpass vectors (`roads`, `water`, `protected`, `buildings`), Copernicus DEM slope, weighted suitability scoring with riparian/protected/steep exclusions, 7×7 land-use transition matrix, and cumulative future allocation (`2031–2076`).
- **Async Background Job Queue (`jobs_service.py`, `job_runner.py`, `worker.py`, `celery_app.py`):** Immediate `202 Accepted` job IDs, live progress stages, crash/stale-job recovery, cancellation, retries, and SHA-256 simulation result cache.
- **Analytics & Insights Dashboard (`AnalyticsInsightsView.jsx`):** 8 collapsible Plotly analytics sections with real raster/vector math, PNG image export, and CSV data export.

---

## 2. Incomplete, Outdated, or Broken Features Identified
1. **Missing `/health` & `/ready` Endpoints + Worker Liveness Heartbeat:**
   - Only `/api/health` exists. Standard orchestration routes `GET /health`, `GET /ready`, and `/api/ready` (checking DB read/write, disk space, GIS packages, Redis/Celery worker availability, or `sqlite_worker` heartbeat) are missing. `worker.py` currently lacks idle periodic heartbeats in SQLite, preventing `/ready` from verifying worker health when the queue is idle.
2. **Reporting Gap for Single-Year Runs (`report_service.py` & `ReportsView.jsx`):**
   - `generate_aoi_report` writes a synthetic partial row to `simulation_runs` for single-year runs, leaves scenario comparison tables blank when only `future_simulations` exists, and misses full baseline quality metadata, land-use transition breakdown, and prediction assumptions. `ReportsView.jsx` HTML links also bypass client error handling.
3. **Unused Legacy Components:**
   - `frontend/src/components/AnalyticsCharts.jsx`, `FuturePredictionSection.jsx`, `LandUseIcons.jsx` (contains legacy symbol icons), `ReportView.jsx`, and `SuitabilityPanel.jsx` have zero active imports anywhere in `frontend/src/`.
4. **Synchronous Blocking Secondary Views & Outdated Copy:**
   - `LandUseComparisonView.jsx` and `HistoricalAnalysisView.jsx` execute synchronous REST calls (`POST /future-simulation`, `POST /historical/analyze`). `docs/architecture.md`, `docs/methodology.md`, and `README.md` reference the early Visakhapatnam prototype and WorldCover-only pipeline rather than current global production architecture.
5. **Branding Consistency:**
   - UI headers, `<title>`, reports, CSV exports, and API metadata still display `AI-G12` instead of **Landora Ai – Global Urban Growth & Land-Use Simulator**.

---

## 3. Security Gaps & Production Deployment Blockers
1. **No HTTP Rate Limiting or Request Size Bounds:** Public search, AOI creation, data ingestion, and job submission endpoints lack rate limiting (`429 Retry-After`) and body-size enforcement.
2. **No Polygon Vertex / Ring Complexity Cap:** `aoi_service.py` validates polygon area (`0.05–625 km²`) and validity, but accepts unlimited GeoJSON vertices/holes (DoS risk during rasterization and Overpass queries).
3. **Raw Internal Errors & Missing Security Headers:** Multiple exception handlers return raw `str(exc)` paths in `500` responses; neither FastAPI nor `frontend/nginx.conf` sets `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, or `HSTS` readiness headers; wildcard CORS in production is not explicitly rejected.
4. **Database, Storage & Backup Architecture (Phases 7 & 10):**
   - Uses single-node SQLite WAL and local `backend/data/`. Lacks PostgreSQL/PostGIS schema + optional metadata sync, lacks S3/MinIO object-storage archival interface for rasters/reports, lacks `/api/metrics` observability telemetry (CPU, memory, disk, worker heartbeats, stage timings), and lacks automated backup/restore tooling.
5. **Container Hardening & Nginx Routing (`backend/Dockerfile`, `docker-compose.yml`, `frontend/nginx.conf`):**
   - Backend container runs as `root`; `worker` service has no Docker `healthcheck`; `nginx.conf` does not proxy `/health`, `/ready`, or `/metrics` cleanly.
