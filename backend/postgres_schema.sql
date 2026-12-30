-- Production PostgreSQL + PostGIS Metadata Schema for Landora Ai
-- Apply automatically via backend/services/postgres_sync.py or manually with psql.

CREATE EXTENSION IF NOT EXISTS postgis;

CREATE TABLE IF NOT EXISTS aois (
    aoi_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    center_lat DOUBLE PRECISION NOT NULL,
    center_lon DOUBLE PRECISION NOT NULL,
    width_km DOUBLE PRECISION NOT NULL,
    height_km DOUBLE PRECISION NOT NULL,
    area_km2 DOUBLE PRECISION NOT NULL,
    utm_epsg INTEGER NOT NULL,
    bbox_wgs84 JSONB NOT NULL,
    utm_bounds JSONB,
    geojson JSONB NOT NULL,
    geom GEOMETRY(Polygon, 4326),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_aois_geom_gist ON aois USING GIST (geom);

CREATE TABLE IF NOT EXISTS datasets (
    id BIGSERIAL PRIMARY KEY,
    aoi_id TEXT NOT NULL REFERENCES aois(aoi_id) ON DELETE CASCADE,
    dataset_type TEXT NOT NULL,
    file_path TEXT NOT NULL,
    s3_uri TEXT,
    source_url TEXT,
    status TEXT NOT NULL,
    metadata_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (aoi_id, dataset_type)
);

CREATE TABLE IF NOT EXISTS future_simulations (
    sim_id TEXT PRIMARY KEY,
    aoi_id TEXT NOT NULL REFERENCES aois(aoi_id) ON DELETE CASCADE,
    years_json JSONB NOT NULL,
    assumptions_json JSONB NOT NULL,
    weights_json JSONB NOT NULL,
    results_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS prediction_jobs (
    job_id TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    aoi_id TEXT,
    cache_key TEXT NOT NULL,
    status TEXT NOT NULL,
    stage TEXT NOT NULL,
    progress_pct INTEGER NOT NULL DEFAULT 0,
    timings_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    result_sim_id TEXT,
    error_text TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_pg_jobs_client_status ON prediction_jobs (client_id, status);
