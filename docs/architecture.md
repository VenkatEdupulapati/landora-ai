# System Architecture — Landora Ai (Global Urban Growth & Land-Use Simulator)

## 1. High-Level Multi-Service Architecture
- **Frontend (`frontend/`):** React 18 SPA bundled with Vite (`dist/`), serving CesiumJS 3D Earth (`GlobeLanding.jsx`), Leaflet interactive satellite + colour-coded Web Mercator Canvas raster visualization (`MapView.jsx`), Plotly Analytics (`AnalyticsInsightsView.jsx`), and Reports/Comparison/Historical views. Configured via `VITE_API_BASE_URL` and served behind Nginx (`frontend/nginx.conf`).
- **Backend API (`backend/main.py`):** Production FastAPI + Uvicorn ASGI service handling request validation, security headers, rate limiting, fast STAC availability checks, prediction job orchestration (`202 Accepted`), gzipped raster grid streaming (`/api/aoi/{id}/raster-grid`), and HTML/Markdown reports.
- **Background GIS Workers (`backend/worker.py` / `backend/celery_app.py`):** Separate worker pool executing windowed COG ingestion, OSM vector clipping, DEM slope computation, historical back-testing, weighted suitability, cellular growth allocation, and PNG/GeoTIFF rendering. Supports both Redis+Celery (`JOB_QUEUE_BACKEND=celery`) and standalone SQLite WAL queue (`JOB_QUEUE_BACKEND=sqlite_worker`).
- **Database & Storage:** SQLite WAL (`backend/app.db`) for local/single-host deployment, optional PostgreSQL + PostGIS schema ([postgres_schema.sql](file:///d:/AI-G12-Urban-Growth-Simulator/backend/postgres_schema.sql)) via `DATABASE_URL`, persistent `/data` storage for clipped GeoTIFFs/COGs/PNGs/reports, and optional S3/R2/MinIO archival (`STORAGE_BACKEND=s3`).

## 2. Coordinate Reference System (CRS) Strategy
1. **API & Vector Exchange:** `EPSG:4326` (WGS84 longitude/latitude GeoJSON).
2. **Spatial Computation:** Dynamic local WGS84 UTM (`EPSG:32601–32660` North, `32701–32760` South) auto-computed from polygon centroid, standardized on a uniform `10 m × 10 m` grid (`1 pixel = 0.0001 km²`).
3. **Interactive Map Visualization:** Reprojected via `rasterio.warp.reproject` onto Web Mercator (`EPSG:3857`) compressed `uint8` class index buffers rendered client-side via `<canvas>` (preserving exact category colours without symbol markers).

## 3. Core Production API Endpoints
- `GET /health` & `GET /api/health` — FastAPI liveness, DB connectivity, folders, GIS package versions, and queue summary.
- `GET /ready` & `GET /api/ready` — Strict readiness probe verifying DB read/write, writable disk & free space, optional Postgres/S3 health, GIS packages, and live worker heartbeats / Celery worker ping (`503` when degraded).
- `GET /api/metrics` — Compute CPU/memory, disk & cache folder breakdown, active workers, average cold runtime, and recent failures.
- `GET /api/locations/search?q=...` & `GET /api/locations/reverse` — Global geocoding via OpenStreetMap Nominatim.
- `POST /api/aoi/polygon` — Custom polygon validation (area `0.05–625 km²`, max `2500` vertices) and UTM registration.
- `POST /api/aoi/{aoi_id}/check-availability/jobs` & `GET .../jobs/{job_id}` — Fast local-cache + concurrent STAC metadata availability check (`checking_cache` → `searching_sentinel2` → `searching_copernicus` → `validating_coverage` → `selecting_observations`).
- `POST /api/predictions/jobs`, `GET .../jobs/{job_id}`, `GET .../result`, `POST .../cancel`, `POST .../retry` — Asynchronous background prediction pipeline with SHA-256 result caching.
- `GET /api/aoi/{aoi_id}/raster-grid` — Gzipped `EPSG:3857` classification & confidence grids for interactive hover/click Canvas inspection.
- `POST /api/aoi/{aoi_id}/historical/analyze` — 2016–2026 observed historical epochs + transition summary.
- `GET /api/aoi/{aoi_id}/report?format=html|markdown` — Downloadable/printable technical report.
