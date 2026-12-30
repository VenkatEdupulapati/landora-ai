# Landora Ai — Complete Production Deployment & Operations Guide

**Landora Ai – Global Urban Growth & Land-Use Simulator** runs completely independently of any IDE or Google Antigravity. All Sentinel-2 compositing, COG streaming, OSM clipping, suitability modeling, historical comparison, and cellular expansion run inside the hosted FastAPI server and background GIS worker pool.

---

## 1. Final Project Architecture
- **Frontend SPA (`frontend/`):** React 18 + Vite production bundle serving CesiumJS 3D Earth (`cesium-static/`), Leaflet interactive colour-coded EPSG:3857 Canvas raster layers, Geoman custom polygon editing, Plotly Analytics, and Printable Reports behind Nginx ([nginx.conf](file:///d:/AI-G12-Urban-Growth-Simulator/frontend/nginx.conf)).
- **Web & GIS API (`backend/main.py`):** Multi-worker FastAPI + Uvicorn ASGI service with request correlation (`X-Request-ID`), JSON access/error logs, security headers, body size caps (`2 MB`), sliding-window rate limiting, `/health`, `/ready`, and `/api/metrics`.
- **GIS Worker Pool (`backend/worker.py` & `backend/celery_app.py`):** Decoupled background workers executing 10 m UTM raster processing (`rasterio`, `geopandas`, `shapely`, `scipy`, `numpy`), crash/heartbeat stale-job recovery, and deterministic SHA-256 caching.
- **Database & Artifact Storage:** SQLite WAL (`app.db`) for zero-dependency single-node containers OR PostgreSQL + PostGIS ([postgres_schema.sql](file:///d:/AI-G12-Urban-Growth-Simulator/backend/postgres_schema.sql)) via `DATABASE_URL`; persistent disk volumes (`/data`) plus optional S3 / Cloudflare R2 / MinIO mirroring (`STORAGE_BACKEND=s3`).

---

## 2. Production Folder Structure
```text
AI-G12-Urban-Growth-Simulator/
├── .env.example                    # Complete backend & infrastructure env template
├── docker-compose.yml              # Redis, API, GIS Worker, Frontend + optional Postgres/MinIO profiles
├── DEPLOY.md                       # Deployment & operations runbook
├── README.md
├── docs/
│   ├── AUDIT_REPORT.md             # Phase 1 audit findings & resolved blockers
│   ├── architecture.md             # CRS & API architecture
│   └── methodology.md              # GIS suitability & exclusions specification
├── backend/
│   ├── Dockerfile                  # Non-root Python 3.12 + GDAL/PROJ/GEOS container
│   ├── config.py                   # Centralized env configuration & JSON logging
│   ├── main.py                     # FastAPI server, security middleware, /health, /ready, /api/metrics
│   ├── models.py                   # Pydantic schemas
│   ├── db.py                       # SQLite WAL engine & optional PostGIS mirror hooks
│   ├── worker.py                   # Standalone SQLite WAL worker w/ 5s liveness heartbeats
│   ├── celery_app.py               # Celery + Redis worker entrypoint
│   ├── postgres_schema.sql         # Production PostGIS schema (GIST geometry index + JSONB)
│   ├── requirements.txt            # Core API & GIS runtime dependencies
│   ├── requirements-worker.txt     # Celery + Redis dependencies
│   ├── requirements-cloud.txt      # Optional psycopg[binary] & boto3 cloud storage adapters
│   ├── scripts/backup_data.py      # Online SQLite WAL + compressed outputs backup tool
│   └── services/                   # Availability STAC check, Sentinel-2 compositing, DEM/OSM, suitability, simulation, storage, locks, reports
└── frontend/
    ├── Dockerfile                  # Node 22 build -> Nginx 1.27 Alpine static runtime
    ├── nginx.conf                  # Reverse proxy (/api, /health, /ready), gzip & security headers
    ├── .env.example                # VITE_API_BASE_URL config
    └── src/                        # React SPA, CesiumJS globe, Leaflet Canvas map, Plotly analytics
```

---

## 3. Required Environment Variables
See [.env.example](file:///d:/AI-G12-Urban-Growth-Simulator/.env.example) and [frontend/.env.example](file:///d:/AI-G12-Urban-Growth-Simulator/frontend/.env.example). Key production settings:
- `APP_ENV=production` & `JSON_LOGS=true`
- `CORS_ORIGINS=https://your-domain.com` *(never leave `*` or localhost in public production)*
- `DATA_DIR=/data` & `DB_PATH=/data/app.db` *(mount on persistent SSD volume)*
- `JOB_QUEUE_BACKEND=celery` *(with `REDIS_URL=redis://redis:6379/0`)* OR `sqlite_worker`
- `WORKER_CONCURRENCY=4`, `MAX_IO_WORKERS=8`, `METADATA_CACHE_TTL_S=21600`
- `RATE_LIMIT_RPM=180`, `RATE_LIMIT_HEAVY_RPM=30`, `MAX_POLYGON_VERTICES=2500`
- `REQUIRE_CLIENT_OWNERSHIP=true` *(recommended on multi-tenant public deployments to isolate job polling/results by `X-Client-ID`)*
- Optional cloud DB/Object Storage: `DATABASE_URL`, `STORAGE_BACKEND=s3`, `S3_BUCKET`, `S3_ENDPOINT_URL`, `S3_REGION`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `INSTALL_CLOUD_EXTRAS=true`
- Frontend: `VITE_API_BASE_URL=` *(empty behind same-origin Nginx `/api` proxy, or `https://api.your-domain.com` for split CDN + API hosting)*

---

## 4. Docker Build & Container Deployment
*(Note: Docker Engine is not installed on the local development machine used to author these files; execute these commands on your Docker host / cloud VM.)*

1. Copy `.env.example` → `.env` and set `CORS_ORIGINS` and secrets.
2. Standard deployment (Frontend + FastAPI + Redis + Celery GIS Worker + Persistent Volumes):
   ```bash
   docker compose build
   docker compose up -d
   ```
3. Full cloud profile with PostgreSQL/PostGIS + MinIO Object Storage:
   ```bash
   INSTALL_CLOUD_EXTRAS=true docker compose --profile postgres --profile s3 build
   docker compose --profile postgres --profile s3 up -d
   ```

---

## 5. Local Production-Mode Execution (Without Docker)
1. **Build Frontend Production Bundle:**
   ```bash
   cd frontend
   npm ci
   npm run build
   # Output: frontend/dist/ (includes cesium-static/ Workers & Assets)
   ```
2. **Start FastAPI (Production ASGI):**
   ```bash
   cd backend
   APP_ENV=production JSON_LOGS=true uvicorn main:app --host 0.0.0.0 --port 8000 --workers 2
   ```
3. **Start Dedicated GIS Background Worker:**
   ```bash
   cd backend
   python worker.py
   ```
4. Serve `frontend/dist/` using Nginx (referencing `frontend/nginx.conf`), Caddy, or `npm run preview -- --host 0.0.0.0 --port 4173`.

---

## 6. Required Cloud Services, Database, Storage & Worker Setup
- **Compute Host (VM / Container Platform):** AWS EC2/ECS, GCP Compute/Cloud Run (note Cloud Run needs Cloud Tasks or dedicated GCE VM/worker for >60s background tasks), DigitalOcean App Platform / Droplet, Fly.io, or Railway with persistent volumes attached to `/data`.
- **Database Setup:**
  - Single-node containers work immediately using SQLite WAL on persistent `/data/app.db`.
  - For PostgreSQL + PostGIS: provision Postgres 16 + PostGIS 3.4, apply `backend/postgres_schema.sql`, install `backend/requirements-cloud.txt`, and set `DATABASE_URL=postgresql://user:pass@host:5432/landora`.
- **Object Storage Setup:** Create an S3 / Cloudflare R2 / MinIO bucket, set `STORAGE_BACKEND=s3`, `S3_BUCKET`, `S3_ENDPOINT_URL`, and credentials via runtime secrets. Generated overlays, GeoTIFFs, reports, and backups mirror automatically without blocking local caching.
- **Worker Setup:** Run `backend/worker.py` (`sqlite_worker`) or `celery -A celery_app worker -Q gis_predictions --concurrency=4` (`celery` + Redis 7). The Docker `worker` healthcheck probes worker liveness automatically.

---

## 7. Domain & HTTPS Reverse Proxy Setup
Place a TLS reverse proxy (Nginx + Let's Encrypt Certbot, Caddy, or Cloudflare Tunnel) in front of the `frontend` (`:80`) or split API (`:8000`):
```nginx
server {
    listen 443 ssl http2;
    server_name app.yourdomain.com;
    # ssl_certificate /etc/letsencrypt/live/app.yourdomain.com/fullchain.pem;
    # ssl_certificate_key /etc/letsencrypt/live/app.yourdomain.com/privkey.pem;
    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    }
}
```
Update `CORS_ORIGINS=https://app.yourdomain.com` in `.env` and restart `api`.

---

## 8. Monitoring, Health Probes, Backup & Crash Recovery
- **Liveness (`GET /health`, `GET /api/health`):** Confirms FastAPI responsiveness, DB read connectivity, folders, and GIS package versions.
- **Readiness (`GET /ready`, `GET /api/ready`):** Returns `200 OK` only when SQLite/Postgres, writable storage (`>= 256 MB` free), GIS packages, and live GIS worker heartbeats (`<= 35s`) / Celery workers pass; returns `503` otherwise.
- **Operational Telemetry (`GET /api/metrics`):** Exposes CPU core count & 1m load, host RAM total/available MB, disk usage & per-folder cache size MB, active worker list, completed/failed counts, average cold duration, and recent error logs.
- **Online Backups:** Schedule daily via cron/systemd timer:
  ```bash
  python backend/scripts/backup_data.py --out /backups
  ```
  Uses SQLite's online `.backup()` API safely alongside live WAL writes, verifies output zip creation, and uploads to S3 when configured.
- **Automatic Recovery:** If `worker.py` crashes mid-job, lingering heartbeats expire (`HEARTBEAT_STALE_S=25s`) and restarting workers automatically reclaim & re-queue interrupted jobs cleanly without marking partial runs `completed`.

---

## 9. Estimated Server Resource Requirements
*(Based on observed 10 m UTM raster processing and concurrent GDAL/Overpass thread pools)*
- **Small / Evaluation Deployment (1–3 concurrent users, polygons `<= 25 km²`):**
  - **vCPU:** 2–4 cores • **RAM:** 4 GB (plus 2 GB swap) • **Storage:** 40 GB SSD (`/data` COG + DEM cache).
- **Recommended Production Deployment (5–15 concurrent users, polygons up to `625 km²`):**
  - **vCPU:** 4–8 cores • **RAM:** 8–16 GB (multiple concurrent `4-worker` COG reprojections + numpy focal filters) • **Storage:** 100+ GB NVMe SSD + S3/R2 object storage.

---

## 10. Verified Limitations & Remaining Actions Before Live Public Launch
- **Verified Code/API Limitations:**
  - `2026` availability depends dynamically on real AWS Element84 Sentinel-2 L2A STAC coverage and `<40%` cloud threshold; cloudy/polar/ocean polygons fall back transparently to verified `2023` IO LULC or `2021` WorldCover with explicit user confirmation.
  - Simulation results (`2031–2076`) are exploratory rule-based weighted suitability allocations, not guaranteed forecasts or parcel zoning instruments.
  - `docker compose build` / `up` was not executed on this Windows workstation because Docker Engine is not installed locally (static Compose/Dockerfile/Nginx audit only).
- **User Actions Required to Go Live (Stopped Before Cloud Provisioning):**
  1. Provision a cloud VM/container host or PaaS account (e.g., AWS, GCP, DigitalOcean, Fly.io, Railway) with Docker & Docker Compose.
  2. Configure DNS `A`/`CNAME` records and TLS certificates (e.g., Certbot or Cloudflare SSL) for your chosen domain.
  3. Create `.env` from `.env.example` with production `CORS_ORIGINS=https://...`, database credentials, and S3 keys (if using object storage), then run `docker compose up -d --build`.
