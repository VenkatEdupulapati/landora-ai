"""SQLite persistence layer for AOIs, cached datasets, and simulation runs."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pyproj import Transformer
from shapely.geometry import shape
from shapely.ops import transform as shapely_transform

from config import DATA_DIR, DB_PATH

BACKEND_DIR = Path(__file__).resolve().parent


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def get_connection(db_path: Path = DB_PATH) -> sqlite3.Connection:
    """Open a SQLite connection configured with WAL concurrency and row dict-style access."""
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA busy_timeout = 15000;")
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(db_path: Path = DB_PATH) -> None:
    """Create application tables if they do not already exist."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with get_connection(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS aois (
                aoi_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                center_lat REAL NOT NULL,
                center_lon REAL NOT NULL,
                width_km REAL NOT NULL,
                height_km REAL NOT NULL,
                area_km2 REAL NOT NULL,
                utm_epsg INTEGER NOT NULL,
                bbox_wgs84 TEXT NOT NULL,
                utm_bounds TEXT,
                geojson TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS datasets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                aoi_id TEXT NOT NULL,
                dataset_type TEXT NOT NULL,
                file_path TEXT NOT NULL,
                source_url TEXT,
                status TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(aoi_id, dataset_type),
                FOREIGN KEY (aoi_id) REFERENCES aois(aoi_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS simulation_runs (
                run_id TEXT PRIMARY KEY,
                aoi_id TEXT NOT NULL,
                weights_json TEXT NOT NULL,
                scenarios_json TEXT NOT NULL,
                summary_json TEXT NOT NULL,
                report_path TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (aoi_id) REFERENCES aois(aoi_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS future_simulations (
                sim_id TEXT PRIMARY KEY,
                aoi_id TEXT NOT NULL,
                years_json TEXT NOT NULL,
                assumptions_json TEXT NOT NULL,
                weights_json TEXT NOT NULL,
                results_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (aoi_id) REFERENCES aois(aoi_id) ON DELETE CASCADE
            );
            """
        )
        # Safe schema migration for existing SQLite databases created before utm_bounds existed.
        cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(aois);").fetchall()
        }
        if "utm_bounds" not in cols:
            conn.execute("ALTER TABLE aois ADD COLUMN utm_bounds TEXT;")


def upsert_aoi(aoi: dict[str, Any], db_path: Path = DB_PATH) -> None:
    """Insert or update a study area (AOI) record."""
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO aois (
                aoi_id, name, center_lat, center_lon, width_km, height_km,
                area_km2, utm_epsg, bbox_wgs84, utm_bounds, geojson, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(aoi_id) DO UPDATE SET
                name = excluded.name,
                utm_bounds = excluded.utm_bounds,
                geojson = excluded.geojson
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
                json.dumps(aoi["utm_bounds"]),
                json.dumps(aoi["geojson"]),
                aoi.get("created_at") or utc_now_iso(),
            ),
        )
    from services.postgres_sync import mirror_aoi_to_postgres

    mirror_aoi_to_postgres(aoi)


def get_aoi(aoi_id: str, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    """Fetch a stored AOI record by ID, or None if not found."""
    with get_connection(db_path) as conn:
        row = conn.execute("SELECT * FROM aois WHERE aoi_id = ?", (aoi_id,)).fetchone()
    if row is None:
        return None
    record = dict(row)
    record["bbox_wgs84"] = json.loads(record["bbox_wgs84"])
    record["geojson"] = json.loads(record["geojson"])
    if record.get("utm_bounds"):
        record["utm_bounds"] = json.loads(record["utm_bounds"])
    else:
        geom = shape(record["geojson"]["features"][0]["geometry"])
        to_utm = Transformer.from_crs(
            "EPSG:4326", f"EPSG:{record['utm_epsg']}", always_xy=True
        ).transform
        uminx, uminy, umaxx, umaxy = shapely_transform(to_utm, geom).bounds
        record["utm_bounds"] = [round(uminx, 3), round(uminy, 3), round(umaxx, 3), round(umaxy, 3)]
    zone = record["utm_epsg"] % 100
    hemi = "N" if record["utm_epsg"] < 32700 else "S"
    record["utm_zone_label"] = f"WGS84 / UTM Zone {zone}{hemi}"
    return record


def save_simulation_run(
    run_id: str,
    aoi_id: str,
    weights: dict[str, Any],
    scenarios: dict[str, Any],
    summary: dict[str, Any],
    report_path: str | None = None,
    db_path: Path = DB_PATH,
) -> None:
    """Persist a completed multi-scenario simulation run in SQLite."""
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO simulation_runs (
                run_id, aoi_id, weights_json, scenarios_json, summary_json, report_path, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id) DO UPDATE SET
                weights_json = excluded.weights_json,
                scenarios_json = excluded.scenarios_json,
                summary_json = excluded.summary_json,
                report_path = COALESCE(excluded.report_path, simulation_runs.report_path)
            """,
            (
                run_id,
                aoi_id,
                json.dumps(weights),
                json.dumps(scenarios),
                json.dumps(summary),
                report_path,
                utc_now_iso(),
            ),
        )


def get_simulation_run(
    run_id: str, db_path: Path = DB_PATH
) -> dict[str, Any] | None:
    """Retrieve a saved simulation run by run_id."""
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM simulation_runs WHERE run_id = ?", (run_id,)
        ).fetchone()
    if row is None:
        return None
    record = dict(row)
    record["weights"] = json.loads(record.pop("weights_json"))
    record["scenarios"] = json.loads(record.pop("scenarios_json"))
    record["summary"] = json.loads(record.pop("summary_json"))
    return record


def get_latest_simulation_run(
    aoi_id: str, db_path: Path = DB_PATH
) -> dict[str, Any] | None:
    """Retrieve the most recent simulation run for an AOI."""
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM simulation_runs WHERE aoi_id = ? ORDER BY created_at DESC LIMIT 1",
            (aoi_id,),
        ).fetchone()
    if row is None:
        return None
    record = dict(row)
    record["weights"] = json.loads(record.pop("weights_json"))
    record["scenarios"] = json.loads(record.pop("scenarios_json"))
    record["summary"] = json.loads(record.pop("summary_json"))
    return record


def upsert_dataset(
    aoi_id: str,
    dataset_type: str,
    file_path: str,
    status: str,
    metadata: dict[str, Any],
    source_url: str | None = None,
    db_path: Path = DB_PATH,
) -> None:
    """Register or update a cached geospatial dataset file for an AOI."""
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO datasets (
                aoi_id, dataset_type, file_path, source_url, status, metadata_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(aoi_id, dataset_type) DO UPDATE SET
                file_path = excluded.file_path,
                source_url = excluded.source_url,
                status = excluded.status,
                metadata_json = excluded.metadata_json,
                created_at = excluded.created_at
            """,
            (
                aoi_id,
                dataset_type,
                file_path,
                source_url,
                status,
                json.dumps(metadata),
                utc_now_iso(),
            ),
        )


def get_dataset(
    aoi_id: str, dataset_type: str, db_path: Path = DB_PATH
) -> dict[str, Any] | None:
    """Retrieve a cached dataset record for an AOI and layer type."""
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM datasets WHERE aoi_id = ? AND dataset_type = ?",
            (aoi_id, dataset_type),
        ).fetchone()
    if row is None:
        return None
    record = dict(row)
    record["metadata"] = json.loads(record.pop("metadata_json"))
    return record


def save_future_simulation(
    sim_id: str,
    aoi_id: str,
    years: list[int],
    assumptions: dict[str, Any],
    weights: dict[str, Any],
    results: dict[str, Any],
    db_path: Path = DB_PATH,
) -> None:
    """Persist a cumulative multi-year future urban growth simulation in SQLite."""
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO future_simulations (
                sim_id, aoi_id, years_json, assumptions_json, weights_json, results_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(sim_id) DO UPDATE SET
                years_json = excluded.years_json,
                assumptions_json = excluded.assumptions_json,
                weights_json = excluded.weights_json,
                results_json = excluded.results_json
            """,
            (
                sim_id,
                aoi_id,
                json.dumps(years),
                json.dumps(assumptions),
                json.dumps(weights),
                json.dumps(results),
                utc_now_iso(),
            ),
        )
    from services.postgres_sync import mirror_prediction_to_postgres

    mirror_prediction_to_postgres(
        sim_id=sim_id,
        aoi_id=aoi_id,
        years=years,
        assumptions=assumptions,
        weights=weights,
        results=results,
    )


def get_latest_future_simulation(
    aoi_id: str, db_path: Path = DB_PATH
) -> dict[str, Any] | None:
    """Retrieve the most recent year-wise future simulation for an AOI."""
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM future_simulations WHERE aoi_id = ? ORDER BY created_at DESC LIMIT 1",
            (aoi_id,),
        ).fetchone()
    if row is None:
        return None
    record = dict(row)
    record["years"] = json.loads(record.pop("years_json"))
    record["assumptions"] = json.loads(record.pop("assumptions_json"))
    record["weights"] = json.loads(record.pop("weights_json"))
    record["results"] = json.loads(record.pop("results_json"))
    return record


def get_workspace_overview(db_path: Path = DB_PATH, limit: int = 15) -> dict[str, Any]:
    """Return read-only SQLite statistics, stored AOIs, datasets, and recent runs."""
    with get_connection(db_path) as conn:
        aoi_count = conn.execute("SELECT COUNT(*) FROM aois;").fetchone()[0]
        ds_count = conn.execute("SELECT COUNT(*) FROM datasets WHERE status = 'ready';").fetchone()[0]
        fut_count = conn.execute("SELECT COUNT(*) FROM future_simulations;").fetchone()[0]
        sim_count = conn.execute("SELECT COUNT(*) FROM simulation_runs;").fetchone()[0]

        aoi_rows = conn.execute(
            "SELECT * FROM aois ORDER BY created_at DESC LIMIT ?;", (limit,)
        ).fetchall()
        ds_rows = conn.execute(
            """
            SELECT aoi_id, dataset_type, status, source_url, metadata_json, created_at
            FROM datasets
            ORDER BY created_at DESC
            LIMIT 40;
            """
        ).fetchall()
        run_rows = conn.execute(
            """
            SELECT fs.sim_id, fs.aoi_id, a.name AS aoi_name, a.area_km2 AS aoi_area_km2,
                   fs.years_json, fs.assumptions_json, fs.results_json, fs.created_at
            FROM future_simulations fs
            LEFT JOIN aois a ON a.aoi_id = fs.aoi_id
            ORDER BY fs.created_at DESC
            LIMIT ?;
            """,
            (limit,),
        ).fetchall()

    aois_list: list[dict[str, Any]] = []
    for r in aoi_rows:
        item = dict(r)
        item["bbox_wgs84"] = json.loads(item["bbox_wgs84"])
        item["geojson"] = json.loads(item["geojson"])
        item["utm_bounds"] = json.loads(item["utm_bounds"]) if item.get("utm_bounds") else None
        zone = item["utm_epsg"] % 100
        hemi = "N" if item["utm_epsg"] < 32700 else "S"
        item["utm_zone_label"] = f"WGS84 / UTM Zone {zone}{hemi}"
        aois_list.append(item)

    datasets_list: list[dict[str, Any]] = []
    for r in ds_rows:
        d = dict(r)
        try:
            d["metadata"] = json.loads(d.pop("metadata_json"))
        except Exception:
            d["metadata"] = {}
        datasets_list.append(d)

    recent_runs: list[dict[str, Any]] = []
    for r in run_rows:
        years = json.loads(r["years_json"])
        assumptions = json.loads(r["assumptions_json"])
        try:
            res = json.loads(r["results_json"])
        except Exception:
            res = {}
        is_single = str(r["sim_id"]).startswith("pred_") or "prediction_details" in res
        summary_info: dict[str, Any] = {}
        if is_single and "urban_expansion" in res:
            ue = res["urban_expansion"]
            summary_info = {
                "kind": res.get("year_classification", "prediction"),
                "year": res.get("year"),
                "built_up_km2": ue.get("future_built_up_km2"),
                "newly_developed_km2": ue.get("newly_developed_km2"),
                "percentage_increase": ue.get("percentage_increase"),
                "growth_profile": assumptions.get("growth_profile"),
            }
        else:
            summary_info = {
                "kind": "multi_scenario",
                "scenarios": res.get("selected_scenarios", []),
            }
        recent_runs.append(
            {
                "sim_id": r["sim_id"],
                "aoi_id": r["aoi_id"],
                "aoi_name": r["aoi_name"] or r["aoi_id"],
                "aoi_area_km2": r["aoi_area_km2"],
                "years": years,
                "is_single_year": is_single,
                "summary": summary_info,
                "created_at": r["created_at"],
            }
        )

    return {
        "counts": {
            "aois": int(aoi_count),
            "cached_datasets": int(ds_count),
            "predictions_and_simulations": int(fut_count + sim_count),
        },
        "aois": aois_list,
        "datasets": datasets_list,
        "recent_runs": recent_runs,
    }


def get_saved_prediction_by_id(
    sim_id: str, db_path: Path = DB_PATH
) -> dict[str, Any] | None:
    """Retrieve a saved prediction or future simulation payload by sim_id."""
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM future_simulations WHERE sim_id = ?;", (sim_id,)
        ).fetchone()
    if row is None:
        return None
    record = dict(row)
    return {
        "sim_id": record["sim_id"],
        "aoi_id": record["aoi_id"],
        "years": json.loads(record["years_json"]),
        "results": json.loads(record["results_json"]),
        "created_at": record["created_at"],
    }
