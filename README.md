# Landora Ai — Global Urban Growth & Land-Use Simulator

A production-ready geospatial platform for worldwide custom-polygon land-use analysis, 2016–2026 satellite history tracking, weighted GIS development suitability modeling, and interactive future urban growth simulation (`2031–2076`).

## Core Capabilities
- **Interactive 3D Earth & Satellite Map:** CesiumJS 3D globe landing (`GlobeLanding.jsx`) + Leaflet Geoman polygon drawing/editing + EPSG:3857 colour-coded Canvas raster layers (`0–100%` opacity, category visibility filters, swipe comparison slider, pixel/patch inspector — zero synthetic icon distortion).
- **Real Global Multi-Source GIS Engine:** Windowed COG ingestion from Sentinel-2 L2A (`2026` multi-seasonal cloud-masked composite), Impact Observatory LULC (`2023`), ESA WorldCover (`2021`), GLC_FCS30D (`2016–2022`), OpenStreetMap Overpass vectors (`roads`, `water`, `protected`, `buildings`), and Copernicus DEM GLO-30 (`slope`).
- **Async Background Workers & High-Speed Caching:** Concurrent 5-stage STAC availability checking (`~1.5–2.2s` cold, `<0.04s` cached), SQLite WAL / Celery+Redis worker queues, crash recovery, regional tile deduplication, and SHA-256 result caching.
- **Analytics & Reports:** 8 collapsible Plotly analytics sections (`7×7` transition matrix heatmap, historical timeline without interpolation, suitability histograms, CSV/PNG exports, HTML/Markdown reports).

---

## Quick Start (Local Development / Production Verification)
1. **Backend API (`http://127.0.0.1:8000`):**
   ```powershell
   backend\.venv\Scripts\python.exe -m uvicorn main:app --app-dir backend --host 127.0.0.1 --port 8000
   ```
2. **Dedicated GIS Worker Process:**
   ```powershell
   backend\.venv\Scripts\python.exe backend\worker.py
   ```
3. **Frontend Dev / Production Build:**
   ```powershell
   npm.cmd --prefix frontend run dev -- --host 127.0.0.1 --port 5173
   # Production build:
   npm.cmd --prefix frontend run build
   ```

For Docker Compose, PostgreSQL/PostGIS, S3/MinIO object storage, TLS domain setup, backups, monitoring (`/health`, `/ready`, `/api/metrics`), and resource sizing, see **[DEPLOY.md](file:///d:/AI-G12-Urban-Growth-Simulator/DEPLOY.md)** and **[docs/AUDIT_REPORT.md](file:///d:/AI-G12-Urban-Growth-Simulator/docs/AUDIT_REPORT.md)**.

## Scientific Transparency
All future land-cover outputs represent scenario-driven GIS suitability allocations—not guaranteed predictions of future urban development or cadastral zoning rules. Historical observations reflect available satellite archives with missing years disclosed explicitly.
