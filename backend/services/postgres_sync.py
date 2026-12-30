"""Optional PostgreSQL/PostGIS metadata mirror & readiness probe when DATABASE_URL is configured."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from config import DATABASE_URL

logger = logging.getLogger("landora-api.postgres")
SCHEMA_FILE = Path(__file__).resolve().parent.parent / "postgres_schema.sql"


def is_postgres_configured() -> bool:
    return bool(DATABASE_URL)


def check_postgres_health() -> dict[str, Any]:
    """Verify PostgreSQL connectivity and PostGIS availability when DATABASE_URL is set."""
    if not DATABASE_URL:
        return {"configured": False, "reachable": None}
    try:
        import psycopg  # type: ignore[import-not-found]

        with psycopg.connect(DATABASE_URL, connect_timeout=4) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1;")
                cur.fetchone()
                try:
                    cur.execute("SELECT PostGIS_Version();")
                    pv = cur.fetchone()
                    postgis_ver = pv[0] if pv else None
                except Exception:
                    postgis_ver = None
        return {"configured": True, "reachable": True, "postgis_version": postgis_ver}
    except Exception as exc:
        logger.warning("PostgreSQL readiness check failed: %s", exc)
        return {"configured": True, "reachable": False, "error": str(exc)}


def ensure_postgres_schema() -> bool:
    """Create PostGIS tables safely when DATABASE_URL is configured."""
    if not DATABASE_URL or not SCHEMA_FILE.is_file():
        return False
    try:
        import psycopg  # type: ignore[import-not-found]

        ddl = SCHEMA_FILE.read_text(encoding="utf-8")
        with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(ddl)
        return True
    except Exception as exc:
        logger.warning("Could not initialize PostgreSQL schema: %s", exc)
        return False


def mirror_aoi_to_postgres(aoi: dict[str, Any]) -> None:
    """Persist validated AOI polygon into PostgreSQL/PostGIS if configured."""
    if not DATABASE_URL:
        return
    try:
        import psycopg  # type: ignore[import-not-found]

        geom_json = json.dumps(aoi["geojson"]["features"][0]["geometry"])
        with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO aois (
                        aoi_id, name, center_lat, center_lon, width_km, height_km,
                        area_km2, utm_epsg, bbox_wgs84, utm_bounds, geojson, geom
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb,
                        ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326)
                    )
                    ON CONFLICT (aoi_id) DO UPDATE SET
                        name = EXCLUDED.name,
                        utm_bounds = EXCLUDED.utm_bounds,
                        geojson = EXCLUDED.geojson,
                        geom = EXCLUDED.geom;
                    """,
                    (
                        aoi["aoi_id"],
                        aoi["name"],
                        aoi["center_lat"],
                        aoi["center_lon"],
                        aoi["width_km"],
                        aoi["height_km"],
                        aoi["area_km2"],
                        aoi["utm_epsg"],
                        json.dumps(aoi["bbox_wgs84"]),
                        json.dumps(aoi.get("utm_bounds")),
                        json.dumps(aoi["geojson"]),
                        geom_json,
                    ),
                )
    except Exception as exc:
        logger.warning("PostGIS AOI mirror skipped: %s", exc)


def mirror_prediction_to_postgres(
    sim_id: str,
    aoi_id: str,
    years: list[int],
    assumptions: dict[str, Any],
    weights: dict[str, Any],
    results: dict[str, Any],
) -> None:
    """Mirror completed prediction metadata into PostgreSQL when configured."""
    if not DATABASE_URL:
        return
    try:
        import psycopg  # type: ignore[import-not-found]

        with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO future_simulations (
                        sim_id, aoi_id, years_json, assumptions_json, weights_json, results_json
                    ) VALUES (%s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb)
                    ON CONFLICT (sim_id) DO UPDATE SET
                        results_json = EXCLUDED.results_json;
                    """,
                    (
                        sim_id,
                        aoi_id,
                        json.dumps(years),
                        json.dumps(assumptions),
                        json.dumps(weights),
                        json.dumps(results),
                    ),
                )
    except Exception as exc:
        logger.warning("PostGIS prediction mirror skipped: %s", exc)
