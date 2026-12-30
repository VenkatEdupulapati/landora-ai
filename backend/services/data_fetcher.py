"""Real public geospatial dataset ingestion, validation, and disk/SQLite caching."""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any, Callable

import certifi
import geopandas as gpd
import numpy as np
import rasterio
import requests
from rasterio.errors import RasterioIOError
from rasterio.features import geometry_mask
from rasterio.io import MemoryFile
from rasterio.merge import merge
from rasterio.windows import from_bounds
from shapely.geometry import LineString, Polygon, mapping, shape
from shapely.ops import polygonize
from shapely.validation import make_valid

from db import DATA_DIR, DB_PATH, get_dataset, upsert_dataset

WORLDCOVER_BASE_URL = (
    "https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map"
)
COPERNICUS_DEM_BASE_URL = "https://copernicus-dem-30m.s3.eu-central-1.amazonaws.com"
GLC_FCS30D_BASE_URL = "https://s3.openlandmap.org/arco"
GLC_FCS30D_SUPPORTED_YEARS = (2014, 2016, 2017, 2018, 2019, 2020, 2021, 2022)

OVERPASS_ENDPOINTS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
)

USER_AGENT = "AI-G12-Urban-Growth-Simulator/1.0 (hackathon-gis-prototype)"


def _worldcover_tile_url(sw_lat: int, sw_lon: int) -> str:
    """Build ESA WorldCover 2021 3x3 degree COG URL from its SW corner."""
    lat_hemi = "N" if sw_lat >= 0 else "S"
    lon_hemi = "E" if sw_lon >= 0 else "W"
    tile_id = f"{lat_hemi}{abs(sw_lat):02d}{lon_hemi}{abs(sw_lon):03d}"
    return f"{WORLDCOVER_BASE_URL}/ESA_WorldCover_10m_2021_v200_{tile_id}_Map.tif"


def _copernicus_dem_tile_url(sw_lat: int, sw_lon: int) -> str:
    """Build Copernicus DEM GLO-30 1x1 degree COG URL from its SW corner."""
    lat_hemi = "N" if sw_lat >= 0 else "S"
    lon_hemi = "E" if sw_lon >= 0 else "W"
    folder = (
        f"Copernicus_DSM_COG_10_{lat_hemi}{abs(sw_lat):02d}_00_"
        f"{lon_hemi}{abs(sw_lon):03d}_00_DEM"
    )
    return f"{COPERNICUS_DEM_BASE_URL}/{folder}/{folder}.tif"


def _intersecting_tile_corners(
    bbox_wgs84: list[float], step_deg: int
) -> list[tuple[int, int]]:
    """Return sorted (sw_lat, sw_lon) grid corners overlapping the WGS84 bbox."""
    min_lon, min_lat, max_lon, max_lat = bbox_wgs84
    lat_start = math.floor(min_lat / step_deg) * step_deg
    lat_end = math.floor(max_lat / step_deg) * step_deg
    lon_start = math.floor(min_lon / step_deg) * step_deg
    lon_end = math.floor(max_lon / step_deg) * step_deg

    corners: list[tuple[int, int]] = []
    lat = lat_start
    while lat <= lat_end:
        lon = lon_start
        while lon <= lon_end:
            corners.append((lat, lon))
            lon += step_deg
        lat += step_deg
    return corners


def _is_cached_valid(
    aoi_id: str, dataset_type: str, force_refresh: bool, db_path: Path = DB_PATH
) -> dict[str, Any] | None:
    """Return existing SQLite dataset record if file exists on disk and is non-empty."""
    if force_refresh:
        return None
    record = get_dataset(aoi_id, dataset_type, db_path=db_path)
    if not record or record.get("status") not in ("ready", "empty"):
        return None
    path = Path(record["file_path"])
    if not path.is_file() or path.stat().st_size == 0:
        return None
    return record


def _glc_fcs30d_url(year: int) -> str:
    """Build OpenLandMap GLC_FCS30D 30m annual global COG URL for historical years."""
    return (
        f"{GLC_FCS30D_BASE_URL}/"
        f"lc_glc.fcs30d_c_30m_s_{year}0101_{year}1231_go_epsg.4326_v20231026.tif"
    )


def _fetch_cog_aoi_window(
    bbox_wgs84: list[float],
    step_deg: int,
    url_builder: Callable[[int, int], str] | None,
    out_path: Path,
    pad_deg: float = 0.015,
    clip_polygon: Any | None = None,
    clip_nodata: int | float | None = None,
    direct_urls: list[str] | None = None,
    cache_namespace: str | None = None,
    force_tile_refresh: bool = False,
) -> tuple[list[str], dict[str, Any]]:
    """Read only the AOI bounding window from remote Cloud-Optimized GeoTIFF tiles (with regional cache & parallel I/O)."""
    import math
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from config import DATA_DIR as _CFG_DATA_DIR, ENABLE_REGIONAL_TILE_CACHE, MAX_IO_WORKERS
    from services.locks import advisory_lock

    min_lon, min_lat, max_lon, max_lat = bbox_wgs84
    q_bounds = (
        max(-180.0, min_lon - pad_deg),
        max(-90.0, min_lat - pad_deg),
        min(180.0, max_lon + pad_deg),
        min(90.0, max_lat + pad_deg),
    )

    if direct_urls:
        candidate_urls = list(direct_urls)
    else:
        assert url_builder is not None
        corners = _intersecting_tile_corners(list(q_bounds), step_deg)
        candidate_urls = [url_builder(sw_lat, sw_lon) for sw_lat, sw_lon in corners]

    used_urls: list[str] = []
    memfiles: list[MemoryFile] = []
    datasets: list[Any] = []

    gdal_env = {
        "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
        "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif",
        "GDAL_HTTP_TIMEOUT": "40",
        "GDAL_HTTP_MAX_RETRY": "3",
        "GDAL_HTTP_RETRY_DELAY": "1",
        "AWS_NO_SIGN_REQUEST": "YES",
        "CURL_CA_BUNDLE": certifi.where(),
    }

    def _read_remote_window_bytes(url: str, sub_bounds: tuple[float, float, float, float]) -> tuple[bytes, str] | None:
        for _attempt in range(2):
            with rasterio.Env(**gdal_env):
                try:
                    with rasterio.open(f"/vsicurl/{url}") as src:
                        ib_left = max(sub_bounds[0], src.bounds.left)
                        ib_bottom = max(sub_bounds[1], src.bounds.bottom)
                        ib_right = min(sub_bounds[2], src.bounds.right)
                        ib_top = min(sub_bounds[3], src.bounds.top)
                        if ib_left >= ib_right or ib_bottom >= ib_top:
                            return None

                        win = (
                            from_bounds(ib_left, ib_bottom, ib_right, ib_top, src.transform)
                            .round_offsets()
                            .round_lengths()
                        )
                        if win.width <= 0 or win.height <= 0:
                            return None

                        data = src.read(window=win)
                        win_transform = src.window_transform(win)
                        profile = src.profile.copy()
                        use_tile = bool(data.shape[1] >= 256 and data.shape[2] >= 256)
                        profile.update(
                            {
                                "driver": "GTiff",
                                "height": data.shape[1],
                                "width": data.shape[2],
                                "transform": win_transform,
                                "tiled": use_tile,
                                "compress": "LZW",
                            }
                        )
                        if use_tile:
                            profile.update({"blockxsize": 256, "blockysize": 256})
                        else:
                            profile.pop("blockxsize", None)
                            profile.pop("blockysize", None)
                        mem = MemoryFile()
                        with mem.open(**profile) as tmp_dst:
                            tmp_dst.write(data)
                        mem.seek(0)
                        raw_bytes = mem.read()
                        mem.close()
                        return raw_bytes, url
                except RasterioIOError:
                    if _attempt == 0:
                        time.sleep(0.5)
                        continue
                    return None
        return None

    # Quantized regional COG cache avoids re-downloading overlapping small/medium city regions,
    # while large bounding boxes fetch tight clipped windows directly without over-downloading margin cells.
    use_regional_cache = (
        ENABLE_REGIONAL_TILE_CACHE
        and bool(cache_namespace)
        and not force_tile_refresh
        and (q_bounds[2] - q_bounds[0]) <= 0.12
        and (q_bounds[3] - q_bounds[1]) <= 0.12
    )

    try:
        if use_regional_cache and cache_namespace:
            cell_deg = 0.12
            lat_i0 = math.floor(q_bounds[1] / cell_deg)
            lat_i1 = math.floor(q_bounds[3] / cell_deg)
            lon_i0 = math.floor(q_bounds[0] / cell_deg)
            lon_i1 = math.floor(q_bounds[2] / cell_deg)
            reg_dir = _CFG_DATA_DIR / "cache" / cache_namespace
            reg_dir.mkdir(parents=True, exist_ok=True)

            def _ensure_cell(li: int, lj: int) -> list[tuple[Path, str]]:
                c_lat = round(li * cell_deg, 4)
                c_lon = round(lj * cell_deg, 4)
                cell_bounds = (
                    max(-180.0, c_lon),
                    max(-90.0, c_lat),
                    min(180.0, round(c_lon + cell_deg, 4)),
                    min(90.0, round(c_lat + cell_deg, 4)),
                )
                cell_path = reg_dir / f"c_{li}_{lj}.tif"
                empty_marker = reg_dir / f"c_{li}_{lj}.empty"
                if cell_path.is_file() and cell_path.stat().st_size > 0:
                    return [(cell_path, f"regional-cache://{cache_namespace}/{cell_path.name}")]
                if empty_marker.is_file():
                    return []

                with advisory_lock(f"regtile_{cache_namespace}_{li}_{lj}"):
                    if cell_path.is_file() and cell_path.stat().st_size > 0:
                        return [(cell_path, f"regional-cache://{cache_namespace}/{cell_path.name}")]
                    if empty_marker.is_file():
                        return []
                    cell_corners = _intersecting_tile_corners(list(cell_bounds), step_deg)
                    cell_urls = (
                        list(direct_urls)
                        if direct_urls
                        else [url_builder(sw_lat, sw_lon) for sw_lat, sw_lon in cell_corners]  # type: ignore[misc]
                    )
                    pieces = []
                    for cu in cell_urls:
                        got = _read_remote_window_bytes(cu, cell_bounds)
                        if got is not None:
                            pieces.append(got)
                    if not pieces:
                        empty_marker.write_text("0", encoding="utf-8")
                        return []
                    if len(pieces) == 1:
                        cell_path.write_bytes(pieces[0][0])
                    else:
                        pmems = [MemoryFile(p[0]) for p in pieces]
                        pds = [m.open() for m in pmems]
                        m_arr, m_tf = merge(pds)
                        mp = pds[0].profile.copy()
                        mp.update({"height": m_arr.shape[1], "width": m_arr.shape[2], "transform": m_tf, "compress": "LZW"})
                        for d in pds:
                            d.close()
                        for m in pmems:
                            m.close()
                        with rasterio.open(cell_path, "w", **mp) as cdst:
                            cdst.write(m_arr)
                    return [(cell_path, pieces[0][1])]

            cell_coords = [(li, lj) for li in range(lat_i0, lat_i1 + 1) for lj in range(lon_i0, lon_i1 + 1)]
            cell_files: list[tuple[Path, str]] = []
            with ThreadPoolExecutor(max_workers=min(4, len(cell_coords))) as cpool:
                for res_list in cpool.map(lambda ij: _ensure_cell(ij[0], ij[1]), cell_coords):
                    cell_files.extend(res_list)

            for cf_path, src_label in cell_files:
                with rasterio.open(cf_path) as csrc:
                    ib_left = max(q_bounds[0], csrc.bounds.left)
                    ib_bottom = max(q_bounds[1], csrc.bounds.bottom)
                    ib_right = min(q_bounds[2], csrc.bounds.right)
                    ib_top = min(q_bounds[3], csrc.bounds.top)
                    if ib_left >= ib_right or ib_bottom >= ib_top:
                        continue
                    win = (
                        from_bounds(ib_left, ib_bottom, ib_right, ib_top, csrc.transform)
                        .round_offsets()
                        .round_lengths()
                    )
                    if win.width <= 0 or win.height <= 0:
                        continue
                    data = csrc.read(window=win)
                    prof = csrc.profile.copy()
                    prof.pop("blockxsize", None)
                    prof.pop("blockysize", None)
                    prof.update({
                        "driver": "GTiff",
                        "height": data.shape[1],
                        "width": data.shape[2],
                        "transform": csrc.window_transform(win),
                        "tiled": False,
                        "compress": "LZW",
                    })
                    mem = MemoryFile()
                    with mem.open(**prof) as tmp_dst:
                        tmp_dst.write(data)
                    memfiles.append(mem)
                    datasets.append(mem.open())
                    used_urls.append(src_label)
        else:
            with ThreadPoolExecutor(max_workers=min(MAX_IO_WORKERS, max(1, len(candidate_urls)))) as rpool:
                futs = [rpool.submit(_read_remote_window_bytes, u, q_bounds) for u in candidate_urls]
                for fut in as_completed(futs):
                    got = fut.result()
                    if got is None:
                        continue
                    raw_bytes, url = got
                    mem = MemoryFile(raw_bytes)
                    memfiles.append(mem)
                    datasets.append(mem.open())
                    used_urls.append(url)

        if not datasets:
            raise RuntimeError(
                "No raster tiles were available for the selected coordinates "
                "(the area may lie entirely over open ocean or be temporarily unreachable)."
            )

        out_path.parent.mkdir(parents=True, exist_ok=True)
        if len(datasets) == 1:
            ds = datasets[0]
            arr = ds.read()
            out_profile = ds.profile.copy()
        else:
            arr, out_transform = merge(datasets)
            out_profile = datasets[0].profile.copy()
            out_profile.update(
                {
                    "height": arr.shape[1],
                    "width": arr.shape[2],
                    "transform": out_transform,
                }
            )

        use_tiled = arr.shape[1] >= 256 and arr.shape[2] >= 256
        out_profile.update({"compress": "LZW", "tiled": use_tiled})
        if use_tiled:
            out_profile.update({"blockxsize": 256, "blockysize": 256})
        else:
            out_profile.pop("blockxsize", None)
            out_profile.pop("blockysize", None)
        if clip_polygon is not None and clip_nodata is not None:
            outside_mask = geometry_mask(
                [clip_polygon],
                out_shape=(arr.shape[1], arr.shape[2]),
                transform=out_profile["transform"],
                invert=False,
                all_touched=True,
            )
            arr[:, outside_mask] = clip_nodata
            out_profile["nodata"] = clip_nodata

        with rasterio.open(out_path, "w", **out_profile) as dst:
            dst.write(arr)

        meta = {
            "width_px": int(arr.shape[2]),
            "height_px": int(arr.shape[1]),
            "crs": str(out_profile.get("crs")),
            "dtype": str(arr.dtype),
            "file_size_kb": round(out_path.stat().st_size / 1024.0, 2),
        }
        return used_urls, meta
    finally:
        for ds in datasets:
            ds.close()
        for mem in memfiles:
            mem.close()


def fetch_worldcover(
    aoi: dict[str, Any], force_refresh: bool = False, db_path: Path = DB_PATH
) -> dict[str, Any]:
    """Fetch, validate, and cache the ESA WorldCover 2021 slice for an AOI under its own cache key."""
    aoi_id = aoi["aoi_id"]
    dataset_key = "worldcover_2021"
    cached = _is_cached_valid(aoi_id, dataset_key, force_refresh, db_path)
    if cached:
        return {
            "dataset_type": dataset_key,
            "status": cached["status"],
            "cache_hit": True,
            "file_path": cached["file_path"],
            "source_url": cached["source_url"],
            "metadata": cached["metadata"],
        }

    out_path = DATA_DIR / "landcover" / f"{aoi_id}_wc2021.tif"
    aoi_polygon = shape(aoi["geojson"]["features"][0]["geometry"])
    used_urls, meta = _fetch_cog_aoi_window(
        aoi["bbox_wgs84"],
        step_deg=3,
        url_builder=_worldcover_tile_url,
        out_path=out_path,
        pad_deg=0.005,
        clip_polygon=aoi_polygon,
        clip_nodata=0,
        cache_namespace="wc2021",
        force_tile_refresh=force_refresh,
    )

    # Validate ESA WorldCover raster classes.
    with rasterio.open(out_path) as src:
        band = src.read(1)
        unique_vals = [int(v) for v in np.unique(band)]
        non_zero = int(np.count_nonzero(band))
    if non_zero == 0:
        out_path.unlink(missing_ok=True)
        raise RuntimeError(
            "Selected area contains only NoData (0) in ESA WorldCover 2021. "
            "Please select a land or coastal study area."
        )

    meta["year"] = 2021
    meta["dataset_name"] = "ESA WorldCover 2021 v200 (10 m)"
    meta["present_classes"] = unique_vals
    meta["valid_pixels"] = non_zero
    source_str = ", ".join(used_urls)
    upsert_dataset(
        aoi_id, dataset_key, str(out_path), "ready", meta, source_str, db_path=db_path
    )
    return {
        "dataset_type": dataset_key,
        "status": "ready",
        "cache_hit": False,
        "file_path": str(out_path),
        "source_url": source_str,
        "metadata": meta,
    }


def fetch_copernicus_dem(
    aoi: dict[str, Any], force_refresh: bool = False, db_path: Path = DB_PATH
) -> dict[str, Any]:
    """Fetch, validate, and cache Copernicus DEM GLO-30 elevation slice for an AOI."""
    aoi_id = aoi["aoi_id"]
    cached = _is_cached_valid(aoi_id, "elevation", force_refresh, db_path)
    if cached:
        return {
            "dataset_type": "elevation",
            "status": cached["status"],
            "cache_hit": True,
            "file_path": cached["file_path"],
            "source_url": cached["source_url"],
            "metadata": cached["metadata"],
        }

    out_path = DATA_DIR / "elevation" / f"{aoi_id}.tif"
    aoi_polygon = shape(aoi["geojson"]["features"][0]["geometry"])
    used_urls, meta = _fetch_cog_aoi_window(
        aoi["bbox_wgs84"],
        step_deg=1,
        url_builder=_copernicus_dem_tile_url,
        out_path=out_path,
        pad_deg=0.005,
        clip_polygon=aoi_polygon,
        clip_nodata=-9999.0,
        cache_namespace="dem_glo30",
        force_tile_refresh=force_refresh,
    )

    with rasterio.open(out_path) as src:
        dem = src.read(1).astype(np.float32)
        if src.nodata is not None:
            dem = np.where(dem == src.nodata, np.nan, dem)
        meta["min_elevation_m"] = round(float(np.nanmin(dem)), 2)
        meta["max_elevation_m"] = round(float(np.nanmax(dem)), 2)
        meta["mean_elevation_m"] = round(float(np.nanmean(dem)), 2)

    source_str = ", ".join(used_urls)
    upsert_dataset(
        aoi_id, "elevation", str(out_path), "ready", meta, source_str, db_path=db_path
    )
    return {
        "dataset_type": "elevation",
        "status": "ready",
        "cache_hit": False,
        "file_path": str(out_path),
        "source_url": source_str,
        "metadata": meta,
    }


def fetch_historical_glc_fcs30d(
    aoi: dict[str, Any],
    year: int,
    force_refresh: bool = False,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    """Fetch, clip to polygon, validate, and cache GLC_FCS30D 30m land cover for 2014 or 2019."""
    if year not in GLC_FCS30D_SUPPORTED_YEARS:
        raise ValueError(f"Unsupported historical year {year}. Supported: {GLC_FCS30D_SUPPORTED_YEARS}")

    aoi_id = aoi["aoi_id"]
    dataset_key = f"historical_{year}"
    cached = _is_cached_valid(aoi_id, dataset_key, force_refresh, db_path)
    if cached:
        return {
            "dataset_type": dataset_key,
            "status": cached["status"],
            "cache_hit": True,
            "file_path": cached["file_path"],
            "source_url": cached["source_url"],
            "metadata": cached["metadata"],
        }

    out_path = DATA_DIR / "historical" / f"{aoi_id}_{year}_glc_fcs30d.tif"
    aoi_polygon = shape(aoi["geojson"]["features"][0]["geometry"])
    url = _glc_fcs30d_url(year)
    used_urls, meta = _fetch_cog_aoi_window(
        aoi["bbox_wgs84"],
        step_deg=5,
        url_builder=None,
        out_path=out_path,
        pad_deg=0.005,
        clip_polygon=aoi_polygon,
        clip_nodata=0,
        direct_urls=[url],
    )

    with rasterio.open(out_path) as src:
        band = src.read(1)
        unique_vals = [int(v) for v in np.unique(band)]
        non_zero = int(np.count_nonzero(band))
    if non_zero == 0:
        out_path.unlink(missing_ok=True)
        raise RuntimeError(
            f"Selected area contains only NoData (0) in GLC_FCS30D {year}."
        )

    meta["year"] = year
    meta["dataset_name"] = f"GLC_FCS30D {year} (30m)"
    meta["present_classes"] = unique_vals
    meta["valid_pixels"] = non_zero
    source_str = ", ".join(used_urls)
    upsert_dataset(
        aoi_id, dataset_key, str(out_path), "ready", meta, source_str, db_path=db_path
    )
    return {
        "dataset_type": dataset_key,
        "status": "ready",
        "cache_hit": False,
        "file_path": str(out_path),
        "source_url": source_str,
        "metadata": meta,
    }


def _query_overpass(query: str, timeout_s: int = 30) -> tuple[dict[str, Any], str]:
    """Execute an Overpass QL query with mirror failover, fast connect timeout, and backoff."""
    last_err: Exception | None = None
    for endpoint in OVERPASS_ENDPOINTS:
        for attempt in range(2):
            try:
                resp = requests.post(
                    endpoint,
                    data={"data": query},
                    headers={"User-Agent": USER_AGENT},
                    timeout=(8, timeout_s + 6),
                )
                if resp.status_code in (429, 502, 503, 504):
                    time.sleep(0.8 * (attempt + 1))
                    continue
                resp.raise_for_status()
                return resp.json(), endpoint
            except requests.RequestException as exc:
                last_err = exc
                time.sleep(0.5)
    raise RuntimeError(
        f"OpenStreetMap Overpass API failed across public mirrors: {last_err}"
    )


def _save_geojson_features(
    features: list[dict[str, Any]],
    out_path: Path,
    aoi_polygon: Any | None = None,
) -> dict[str, Any]:
    """Spatial-index filter + clip to AOI boundary, validate geometries, and write GeoJSON."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    empty_fc = {
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": "EPSG:4326"}},
        "features": [],
    }
    if not features:
        out_path.write_text(json.dumps(empty_fc), encoding="utf-8")
        return {"feature_count": 0, "file_size_kb": round(out_path.stat().st_size / 1024.0, 2)}

    geoms = [f["geometry"] for f in features]
    props = [f["properties"] for f in features]
    gdf = gpd.GeoDataFrame(props, geometry=geoms, crs="EPSG:4326")

    if aoi_polygon is not None and not gdf.empty:
        # Spatial R-tree pre-filter before precise polygon clipping
        try:
            cand_idx = gdf.sindex.query(aoi_polygon, predicate="intersects")
            gdf = gdf.iloc[cand_idx].copy()
        except Exception:
            pass
        if not gdf.empty:
            gdf = gpd.clip(gdf, aoi_polygon)
            gdf = gdf[~gdf.geometry.is_empty & gdf.geometry.notnull()].copy()

    if gdf.empty:
        out_path.write_text(json.dumps(empty_fc), encoding="utf-8")
        return {"feature_count": 0, "file_size_kb": round(out_path.stat().st_size / 1024.0, 2)}

    gdf.to_file(out_path, driver="GeoJSON")
    return {
        "feature_count": int(len(gdf)),
        "file_size_kb": round(out_path.stat().st_size / 1024.0, 2),
    }


def _clean_polygon(coords: list[tuple[float, float]]) -> Polygon | None:
    """Create a valid Shapely polygon from closed ring coordinates."""
    if len(coords) < 4 or coords[0] != coords[-1]:
        return None
    poly = Polygon(coords)
    if not poly.is_valid:
        poly = make_valid(poly)
    if poly.is_empty:
        return None
    if poly.geom_type == "Polygon":
        return poly
    return None


def _parse_overpass_elements(
    elements: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Split Overpass elements into road, water, and building GeoJSON-ready records."""
    nodes: dict[int, tuple[float, float]] = {}
    way_coords: dict[int, list[tuple[float, float]]] = {}
    ways: list[dict[str, Any]] = []
    relations: list[dict[str, Any]] = []

    # Pass 1: Collect nodes first because Overpass outputs ways before child nodes (`>;`).
    for el in elements:
        etype = el.get("type")
        if etype == "node" and "lon" in el and "lat" in el:
            nodes[el["id"]] = (float(el["lon"]), float(el["lat"]))
        elif etype == "way":
            ways.append(el)
        elif etype == "relation":
            relations.append(el)

    # Pass 2: Resolve ordered node coordinates for every way.
    for way in ways:
        coords = [nodes[nid] for nid in way.get("nodes", []) if nid in nodes]
        way_coords[way["id"]] = coords

    roads: list[dict[str, Any]] = []
    water: list[dict[str, Any]] = []
    buildings: list[dict[str, Any]] = []

    for way in ways:
        tags = way.get("tags") or {}
        coords = way_coords.get(way["id"], [])
        if len(coords) < 2:
            continue

        if "highway" in tags:
            roads.append(
                {
                    "geometry": LineString(coords),
                    "properties": {
                        "osm_id": way["id"],
                        "highway": str(tags.get("highway")),
                        "name": tags.get("name"),
                    },
                }
            )
            continue

        is_water_tag = (
            tags.get("natural") == "water"
            or tags.get("landuse") == "reservoir"
            or "water" in tags
            or "waterway" in tags
        )
        if is_water_tag:
            poly = _clean_polygon(coords)
            geom = poly if poly is not None else LineString(coords)
            water.append(
                {
                    "geometry": geom,
                    "properties": {
                        "osm_id": way["id"],
                        "waterway": tags.get("waterway"),
                        "natural": tags.get("natural"),
                        "name": tags.get("name"),
                    },
                }
            )
            continue

        if "building" in tags:
            poly = _clean_polygon(coords)
            if poly is not None:
                buildings.append(
                    {
                        "geometry": poly,
                        "properties": {
                            "osm_id": way["id"],
                            "building": str(tags.get("building")),
                        },
                    }
                )

    # Assemble multi-way water relations (lakes, riverbanks, reservoirs).
    for rel in relations:
        tags = rel.get("tags") or {}
        if not (tags.get("natural") == "water" or "water" in tags or "waterway" in tags):
            continue
        lines = []
        for member in rel.get("members", []):
            if member.get("type") == "way" and member.get("role", "outer") in ("outer", ""):
                c = way_coords.get(member["ref"], [])
                if len(c) >= 2:
                    lines.append(LineString(c))
        for poly in polygonize(lines):
            if poly.is_valid and not poly.is_empty:
                water.append(
                    {
                        "geometry": poly,
                        "properties": {
                            "osm_id": rel["id"],
                            "waterway": tags.get("waterway"),
                            "natural": tags.get("natural"),
                            "name": tags.get("name"),
                        },
                    }
                )

    return roads, water, buildings


def _extract_protected_elements(elements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Extract mapped protected/conservation/reserve polygons from an Overpass payload."""
    nodes: dict[int, tuple[float, float]] = {}
    way_coords: dict[int, list[tuple[float, float]]] = {}
    protected: list[dict[str, Any]] = []
    for el in elements:
        if el.get("type") == "node" and "lon" in el and "lat" in el:
            nodes[el["id"]] = (float(el["lon"]), float(el["lat"]))
    for el in elements:
        if el.get("type") == "way":
            coords = [nodes[nid] for nid in el.get("nodes", []) if nid in nodes]
            way_coords[el["id"]] = coords
            tags = el.get("tags") or {}
            is_prot = (
                tags.get("boundary") in ("protected_area", "national_park")
                or tags.get("leisure") in ("nature_reserve", "park")
                or tags.get("landuse") in ("conservation",)
            )
            if is_prot and len(coords) >= 4:
                poly = _clean_polygon(coords)
                if poly is not None:
                    protected.append({"geometry": poly, "properties": {"osm_id": el["id"], "name": tags.get("name"), "protection": tags.get("boundary") or tags.get("leisure") or tags.get("landuse")}})
    for el in elements:
        if el.get("type") != "relation":
            continue
        tags = el.get("tags") or {}
        if not (tags.get("boundary") in ("protected_area", "national_park") or tags.get("leisure") == "nature_reserve"):
            continue
        lines = []
        for m in el.get("members", []):
            if m.get("type") == "way" and m.get("role", "outer") in ("outer", ""):
                c = way_coords.get(m["ref"], [])
                if len(c) >= 2:
                    lines.append(LineString(c))
        for poly in polygonize(lines):
            if poly.is_valid and not poly.is_empty:
                protected.append({"geometry": poly, "properties": {"osm_id": el["id"], "name": tags.get("name"), "protection": tags.get("boundary") or tags.get("leisure")}})
    return protected


def fetch_osm_layers(
    aoi: dict[str, Any],
    include_buildings: bool = True,
    force_refresh: bool = False,
    db_path: Path = DB_PATH,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Fetch, parse, spatial-clip, and cache OSM roads, water, protected areas, and buildings concurrently."""
    from concurrent.futures import ThreadPoolExecutor

    aoi_id = aoi["aoi_id"]
    warnings: list[str] = []
    results: dict[str, dict[str, Any]] = {}

    roads_cached = _is_cached_valid(aoi_id, "roads", force_refresh, db_path)
    water_cached = _is_cached_valid(aoi_id, "water", force_refresh, db_path)
    protected_cached = _is_cached_valid(aoi_id, "protected", force_refresh, db_path)
    buildings_cached = _is_cached_valid(aoi_id, "buildings", force_refresh, db_path)

    min_lon, min_lat, max_lon, max_lat = aoi["bbox_wgs84"]
    aoi_polygon = shape(aoi["geojson"]["features"][0]["geometry"])
    pad = 0.002
    s, w, n, e = min_lat - pad, min_lon - pad, max_lat + pad, max_lon + pad

    def _fetch_rw() -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        if roads_cached and water_cached and protected_cached:
            for dtype, rec in (("roads", roads_cached), ("water", water_cached), ("protected", protected_cached)):
                out[dtype] = {
                    "dataset_type": dtype,
                    "status": rec["status"],
                    "cache_hit": True,
                    "file_path": rec["file_path"],
                    "source_url": rec["source_url"],
                    "metadata": rec["metadata"],
                }
            return out

        rw_query = f"""
        [out:json][timeout:30];
        (
          way["highway"]({s},{w},{n},{e});
          way["waterway"]({s},{w},{n},{e});
          way["natural"="water"]({s},{w},{n},{e});
          relation["natural"="water"]({s},{w},{n},{e});
          way["landuse"="reservoir"]({s},{w},{n},{e});
          way["water"]({s},{w},{n},{e});
          way["boundary"="protected_area"]({s},{w},{n},{e});
          relation["boundary"="protected_area"]({s},{w},{n},{e});
          way["boundary"="national_park"]({s},{w},{n},{e});
          way["leisure"="nature_reserve"]({s},{w},{n},{e});
          way["landuse"="conservation"]({s},{w},{n},{e});
        );
        out body;
        >;
        out skel qt;
        """
        raw_rw, endpoint_rw = _query_overpass(rw_query, timeout_s=30)
        elems = raw_rw.get("elements", [])
        roads_feats, water_feats, _ = _parse_overpass_elements(elems)
        prot_feats = _extract_protected_elements(elems)

        for dtype, feats in (("roads", roads_feats), ("water", water_feats), ("protected", prot_feats)):
            out_path = DATA_DIR / dtype / f"{aoi_id}.geojson"
            meta = _save_geojson_features(feats, out_path, aoi_polygon=aoi_polygon)
            status = "ready" if meta["feature_count"] > 0 else "empty"
            upsert_dataset(aoi_id, dtype, str(out_path), status, meta, endpoint_rw, db_path=db_path)
            out[dtype] = {
                "dataset_type": dtype,
                "status": status,
                "cache_hit": False,
                "file_path": str(out_path),
                "source_url": endpoint_rw,
                "metadata": meta,
            }
        return out

    def _fetch_bldgs() -> tuple[dict[str, Any] | None, str | None]:
        if not include_buildings:
            return None, None
        if buildings_cached:
            return {
                "dataset_type": "buildings",
                "status": buildings_cached["status"],
                "cache_hit": True,
                "file_path": buildings_cached["file_path"],
                "source_url": buildings_cached["source_url"],
                "metadata": buildings_cached["metadata"],
            }, None
        bldg_path = DATA_DIR / "buildings" / f"{aoi_id}.geojson"
        bldg_query = f"""
        [out:json][timeout:28];
        (
          way["building"]({s},{w},{n},{e});
        );
        out body;
        >;
        out skel qt;
        """
        try:
            raw_b, endpoint_b = _query_overpass(bldg_query, timeout_s=28)
            _, _, b_feats = _parse_overpass_elements(raw_b.get("elements", []))
            meta_b = _save_geojson_features(b_feats, bldg_path, aoi_polygon=aoi_polygon)
            status_b = "ready" if meta_b["feature_count"] > 0 else "empty"
            upsert_dataset(aoi_id, "buildings", str(bldg_path), status_b, meta_b, endpoint_b, db_path=db_path)
            return {
                "dataset_type": "buildings",
                "status": status_b,
                "cache_hit": False,
                "file_path": str(bldg_path),
                "source_url": endpoint_b,
                "metadata": meta_b,
            }, None
        except Exception as exc:
            return {
                "dataset_type": "buildings",
                "status": "unavailable",
                "cache_hit": False,
                "file_path": str(bldg_path),
                "source_url": None,
                "metadata": {},
            }, f"OSM building footprints skipped ({exc}). Simulation will still use land-cover built-up data."

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="osm-io") as opool:
        f_rw = opool.submit(_fetch_rw)
        f_b = opool.submit(_fetch_bldgs)
        results.update(f_rw.result())
        b_res, b_warn = f_b.result()
        if b_res is not None:
            results["buildings"] = b_res
        if b_warn:
            warnings.append(b_warn)

    return results, warnings


def assess_and_resolve_baseline(
    aoi: dict[str, Any],
    include_dem: bool = True,
    include_buildings: bool = True,
    force_refresh: bool = False,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    """Resolve the preferred 2026 baseline (Sentinel-2 composite) or latest validated observation."""
    from services.sentinel_baseline_service import build_sentinel2_2026_composite, fetch_io_lulc

    aoi_id = aoi["aoi_id"]
    warnings: list[str] = []
    datasets: dict[str, Any] = {}

    from concurrent.futures import ThreadPoolExecutor

    if not force_refresh:
        cached_lc = get_dataset(aoi_id, "landcover", db_path=db_path)
        cached_meta = (cached_lc or {}).get("metadata") or {}
        cache_version_ok = (cached_meta.get("baseline_year") != 2026) or (
            cached_meta.get("classifier_version") == "2.0"
        )
        if (
            cached_lc
            and cached_lc.get("status") == "ready"
            and cached_meta.get("baseline_year")
            and cache_version_ok
            and Path(cached_lc["file_path"]).is_file()
        ):
            # Fast cache hit for an already validated observation baseline
            with ThreadPoolExecutor(max_workers=2) as pool:
                f_osm = pool.submit(fetch_osm_layers, aoi, include_buildings=include_buildings, force_refresh=False, db_path=db_path)
                f_dem = pool.submit(fetch_copernicus_dem, aoi, force_refresh=False, db_path=db_path) if include_dem else None
                osm_results, osm_warnings = f_osm.result()
                datasets.update(osm_results)
                warnings.extend(osm_warnings)
                if f_dem is not None:
                    try:
                        datasets["elevation"] = f_dem.result()
                    except Exception:
                        pass
            datasets["landcover"] = {
                "dataset_type": "landcover",
                "status": "ready",
                "cache_hit": True,
                "file_path": cached_lc["file_path"],
                "source_url": cached_lc["source_url"],
                "metadata": cached_lc["metadata"],
            }
            return {
                "aoi_id": aoi_id,
                "datasets": datasets,
                "warnings": warnings,
                "baseline_info": cached_lc["metadata"],
            }

    # Concurrent multi-source acquisition: OSM vectors + Copernicus DEM + Sentinel-2 2026 composite
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="base-io") as bpool:
        osm_fut = bpool.submit(
            fetch_osm_layers,
            aoi,
            include_buildings=include_buildings,
            force_refresh=force_refresh,
            db_path=db_path,
        )
        dem_fut = (
            bpool.submit(
                fetch_copernicus_dem,
                aoi,
                force_refresh=force_refresh,
                db_path=db_path,
            )
            if include_dem
            else None
        )
        s2_fut = bpool.submit(
            build_sentinel2_2026_composite,
            aoi,
            force_refresh=force_refresh,
            db_path=db_path,
            pre_osm_wait=lambda: osm_fut.result(),
        )

        osm_results, osm_warnings = osm_fut.result()
        datasets.update(osm_results)
        warnings.extend(osm_warnings)

        if dem_fut is not None:
            try:
                datasets["elevation"] = dem_fut.result()
            except Exception as exc:
                warnings.append(
                    f"Copernicus DEM elevation unavailable ({exc}). Suitability will run without terrain slope."
                )
                datasets["elevation"] = {
                    "dataset_type": "elevation",
                    "status": "unavailable",
                    "cache_hit": False,
                    "file_path": "",
                    "source_url": None,
                    "metadata": {},
                }

        s2_res = s2_fut.result()

    s2_meta = s2_res.get("metadata", {})
    datasets["s2_2026_composite"] = s2_res

    chosen_lc: dict[str, Any] | None = None
    fallback_reason: str | None = None

    if s2_res.get("status") == "ready" and s2_meta.get("reliable"):
        baseline_meta = {
            **s2_meta,
            "baseline_year": 2026,
            "baseline_source": s2_meta.get("dataset_name", "Sentinel-2 L2A 2026 Composite (10 m)"),
            "is_2026_validated": True,
            "fallback_reason": None,
        }
        chosen_lc = s2_res
    else:
        fallback_reason = s2_meta.get("reason") or "Reliable cloud-free 2026 Sentinel-2 observations were unavailable for this polygon."
        # Honest fallback strictly in reverse chronological order: 2023 IO 10m -> 2022 GLC 30m -> 2021 WorldCover 10m
        try:
            io23 = fetch_io_lulc(aoi, year=2023, force_refresh=force_refresh, db_path=db_path)
            chosen_lc = io23
            m23 = io23["metadata"]
            baseline_meta = {
                **m23,
                "baseline_year": 2023,
                "baseline_source": "Impact Observatory / Esri 10m Annual LULC (2023)",
                "is_2026_validated": False,
                "fallback_reason": fallback_reason,
                "s2_2026_check": s2_meta,
            }
        except Exception:
            try:
                glc22 = fetch_historical_glc_fcs30d(aoi, year=2022, force_refresh=force_refresh, db_path=db_path)
                chosen_lc = glc22
                m22 = glc22["metadata"]
                baseline_meta = {
                    **m22,
                    "baseline_year": 2022,
                    "baseline_source": "OpenLandMap GLC_FCS30D (2022, 30 m)",
                    "observation_dates": ["2022-01-01 to 2022-12-31"],
                    "is_2026_validated": False,
                    "fallback_reason": fallback_reason,
                    "s2_2026_check": s2_meta,
                }
            except Exception:
                wc21 = fetch_worldcover(aoi, force_refresh=force_refresh, db_path=db_path)
                chosen_lc = wc21
                m21 = wc21["metadata"]
                baseline_meta = {
                    **m21,
                    "baseline_year": 2021,
                    "baseline_source": "ESA WorldCover 2021 v200 (10 m)",
                    "observation_dates": ["2021-01-01 to 2021-12-31"],
                    "is_2026_validated": False,
                    "fallback_reason": fallback_reason,
                    "s2_2026_check": s2_meta,
                }
        warnings.append(
            f"Validated 2026 land cover unavailable ({fallback_reason}). Using actual {baseline_meta['baseline_year']} observation ({baseline_meta['baseline_source']})."
        )

    assert chosen_lc is not None
    upsert_dataset(
        aoi_id,
        "landcover",
        chosen_lc["file_path"],
        "ready",
        baseline_meta,
        chosen_lc.get("source_url"),
        db_path=db_path,
    )
    datasets["landcover"] = {
        "dataset_type": "landcover",
        "status": "ready",
        "cache_hit": bool(chosen_lc.get("cache_hit", False)),
        "file_path": chosen_lc["file_path"],
        "source_url": chosen_lc.get("source_url"),
        "metadata": baseline_meta,
    }
    return {
        "aoi_id": aoi_id,
        "datasets": datasets,
        "warnings": warnings,
        "baseline_info": baseline_meta,
    }


def fetch_all_aoi_datasets(
    aoi: dict[str, Any],
    include_dem: bool = True,
    include_buildings: bool = True,
    force_refresh: bool = False,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    """Orchestrate global 2026-preferred public dataset ingestion and caching for a study area."""
    return assess_and_resolve_baseline(
        aoi,
        include_dem=include_dem,
        include_buildings=include_buildings,
        force_refresh=force_refresh,
        db_path=db_path,
    )
